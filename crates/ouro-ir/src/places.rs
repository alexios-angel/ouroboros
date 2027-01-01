//! Names the addresses of data that are kept, compared or counted from.
//!
//! An address that ends a walk over an object is counted from that object,
//! whose end it is, and not from whatever lies after it.

use ouro_core::Opcode::{IntAdd, IntEqual, IntLess, IntLessEqual, IntNotEqual, IntSub};
use smallvec::SmallVec;

use crate::Stop;
use crate::addresses::Role;
use crate::function::{Def, OpId, ValueId};
use crate::inputs::sides;
use crate::kinds::{High, Kind, Pcode};
use crate::objects::{NEAR, Object};
use crate::types::{Naming, Slot, Stands};
use crate::worklist::{Values, Walk};

/// Whether an operation compares two addresses.
fn compares(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Compute(IntEqual | IntNotEqual | IntLess | IntLessEqual)
    )
}

impl Naming<'_, '_> {
    /// The object an address is counted from, which may lie beside it. None
    /// for what is no name of an address.
    fn home(&self, op: OpId) -> Option<Object> {
        let Kind::High(High::Symbol {
            address, offset, ..
        }) = self.function[op].kind
        else {
            return None;
        };
        let start = address.wrapping_sub(offset.unwrap_or(0) as u64);
        self.known.objects.object_at(start)
    }

    /// Make a name the address in an object, and no text of its own.
    fn count_from(&mut self, op: OpId, whole: Object) {
        if let Kind::High(High::Symbol { address, .. }) = self.function[op].kind {
            self.function[op].kind = self.known.part(whole, address).into();
        }
    }

    /// The arguments of blocks that branches hand a value on as.
    fn carried(&self, value: ValueId) -> impl Iterator<Item = ValueId> {
        let function = &*self.function;
        let readers = function.readers(value);
        readers.filter_map(|reader| function.handed_on_as(reader))
    }

    /// Whether a loop that begins at a number reads or writes through what it
    /// walks with.
    fn is_walked(&self, value: ValueId) -> bool {
        let function = &*self.function;
        let mut values = Values::default();
        values.add(self.carried(value));
        while let Some(value) = values.next() {
            let reaches = function.readers(value).any(|reader| {
                let kind = &function[reader.op].kind;
                reader.index == 0 && matches!(kind, Kind::Pcode(Pcode::Load | Pcode::Store))
            });
            if reaches {
                return true;
            }
            values.add(self.carried(value));
        }
        false
    }

    /// What is done with an address that an operation is given and does not
    /// compare. None where nothing says that the number is one. What the code
    /// works out from an address it makes in the same object is known by its
    /// use: it is added to, or a loop walks on from there.
    fn use_of(&self, (op, index): Slot, address: u64) -> Option<Role> {
        let held = &self.function[op];
        let is_made = self.known.is_made(address);
        let is_moved = || self.known.is_moved(address);
        let is_branch = !held.successors.is_empty();
        let is_used = match held.kind {
            Kind::High(High::ArrayIndex { .. }) => index == 0 || is_made,
            Kind::Compute(IntAdd) => is_made || is_moved(),
            _ if is_made => return Some(Role::Value),
            _ => is_branch && is_moved() && self.is_walked(held.operands[index]),
        };
        is_used.then_some(Role::Address)
    }

    /// Name an address that an operation is given and does not compare.
    fn name_kept(&mut self, (op, index): Slot) -> Result<bool, Stop> {
        // Without a number another branch hands it on as well, and it has its
        // name.
        let address = self.number(self.function[op].operands[index]);
        let role = address.and_then(|address| self.use_of((op, index), address));
        role.map_or(Ok(false), |role| self.name((op, index), role))
    }

    /// The names of the objects an address may have been counted from, back
    /// through what works it out and through loops.
    pub(crate) fn counted(&self, value: ValueId) -> Result<Vec<OpId>, Stop> {
        let function = &*self.function;
        let mut found = Vec::new();
        let mut values = Values::from(value);
        while let Some(value) = values.next() {
            match function[value].def {
                Def::Argument { block, index } => values.add(function.arriving(block, index)?),
                Def::Result { op, .. } => match function[op].kind {
                    Kind::High(High::Symbol { .. }) => found.push(op),
                    Kind::Compute(_)
                    | Kind::High(High::ArrayIndex { .. } | High::FieldAccess { .. }) => {
                        values.add(function[op].operands.iter().copied());
                    }
                    _ => {}
                },
            }
        }
        Ok(found)
    }

    /// The one object that every name of `names` is counted from.
    pub(crate) fn only_home(&self, names: &[OpId]) -> Option<Object> {
        let mut homes = names.iter().map(|name| self.home(*name));
        let first = homes.next()??;
        homes.all(|home| home == Some(first)).then_some(first)
    }

    /// What a value is a constant away from.
    fn away_from(&self, value: ValueId) -> Result<Option<ValueId>, Stop> {
        let parts = sides(self.function, value, IntAdd)?;
        let parts = parts.filter(|(_, by)| self.function.constant(*by).is_some());
        Ok(parts.map(|(base, _)| base))
    }

    /// The names a value is only ever a constant away from. None where it may
    /// be the address of anything.
    fn only_counted(&self, value: ValueId) -> Result<Option<Vec<OpId>>, Stop> {
        let function = &*self.function;
        let mut names = Vec::new();
        let mut values = Values::from(value);
        while let Some(value) = values.next() {
            let from = match function[value].def {
                Def::Argument { block, index } => function.arriving(block, index)?,
                Def::Result { op, .. }
                    if matches!(function[op].kind, Kind::High(High::Symbol { .. })) =>
                {
                    names.push(op);
                    continue;
                }
                Def::Result { .. } => self.away_from(value)?.into_iter().collect(),
            };
            if from.is_empty() {
                return Ok(None);
            }
            values.add(from);
        }
        Ok(Some(names))
    }

    /// The object that begins a few bytes after an address, where the value
    /// compared with it is only ever counted from that object: a walk down an
    /// array ends before its start.
    fn passed(&self, value: ValueId, address: u64) -> Result<Option<Object>, Stop> {
        let names = self.only_counted(value)?;
        let home = names.and_then(|names| self.only_home(&names));
        Ok(home.filter(|home| address < home.address && home.address - address <= NEAR))
    }

    /// The object an address is the end of for a value that is compared with
    /// it. It is one that the value may be counted from.
    fn end(&self, value: ValueId, address: u64) -> Result<Option<Object>, Stop> {
        let last = address.checked_sub(1);
        let whole = match self.passed(value, address)? {
            None => last.and_then(|last| self.known.objects.object_at(last)),
            found => found,
        };
        let names = self.counted(value)?;
        Ok(whole.filter(|_| names.iter().any(|name| self.home(*name) == whole)))
    }

    /// Name an address something is compared with: as the end of the object
    /// the other side is counted from, where it is that.
    fn name_end(&mut self, (op, index): Slot) -> Result<bool, Stop> {
        let operands = &self.function[op].operands;
        let (value, other) = (operands[index], operands[1 - index]);
        let Some(address) = self.number(value) else {
            return Ok(false);
        };
        let Some(whole) = self.end(other, address)? else {
            return Ok(self.known.is_made(address) && self.name((op, index), Role::Value)?);
        };
        let end = self.known.part(whole, address);
        self.replace((op, index), Some(Stands::from(end)))
    }

    /// Which operands of an operation are numbers as wide as an address.
    fn numbers(&self, op: OpId) -> Result<SmallVec<[usize; 2]>, Stop> {
        let function = &*self.function;
        let mut found = SmallVec::new();
        for (index, value) in function[op].operands.iter().enumerate() {
            if function.constant(*value).is_some() && function.size_of(*value)? == self.pointer {
                found.push(index);
            }
        }
        Ok(found)
    }

    /// Whether something tells where a named address is from another.
    fn is_placed(&self, name: OpId) -> bool {
        let function = &*self.function;
        let mut readers = function.readers(function.result(name));
        readers.any(|reader| {
            let kind = &function[reader.op].kind;
            compares(kind) || *kind == IntSub
        })
    }

    /// Write the texts of one object as addresses in it where another address
    /// is taken from one of them, or is compared with one: a text written
    /// twice may be in two places, and where a walk begins and ends is in one.
    fn place_texts(&mut self) {
        let mut names = Vec::new();
        for op in self.function.every_op() {
            names.extend(self.home(op).map(|home| (home.address, home, op)));
        }
        names.sort_by_key(|(address, ..)| *address);
        let groups = names.chunk_by(|one, next| one.0 == next.0);
        let placed = groups
            .filter(|group| group.len() > 1 && group.iter().any(|(.., op)| self.is_placed(*op)));
        for (_, home, op) in placed.flatten().copied().collect::<Vec<_>>() {
            self.count_from(op, home);
        }
    }

    /// Name the addresses of data that are kept, compared or counted from.
    /// Says whether there is one.
    pub(crate) fn name_places(&mut self) -> Result<bool, Stop> {
        let mut changed = false;
        let mut compared = Vec::new();
        let mut walk = Walk::over(self.function);
        while let Some(op) = walk.next(self.function) {
            let numbers = self.numbers(op)?;
            if compares(&self.function[op].kind) {
                compared.extend(numbers.into_iter().map(|index| (op, index)));
                continue;
            }
            for index in numbers {
                changed |= self.name_kept((op, index))?;
            }
        }
        for slot in compared {
            changed |= self.name_end(slot)?;
        }
        let mut walk = Walk::over(self.function);
        while let Some(op) = walk.next(self.function) {
            changed |= self.name_difference(op)?;
        }
        self.place_texts();
        Ok(changed)
    }
}

#[cfg(test)]
mod tests {
    use crate::objects::Facts;
    use crate::testing::back;
    use crate::told::{
        COUNTS, FACTS, LIMIT, TABLE, TEXTS, WRITABLE, assert_named, call, field, item, laid_out,
        load, number, part, program, store, sum, text,
    };

    /// A loop that walks from `%start` on, so many bytes at a time, until it is
    /// at `%stop`.
    fn walk([start, stop]: [String; 2], by: i64) -> [String; 8] {
        let test = "%d = \"pcode.int_equal\"(%next, %stop) : (i64, i64) -> i8\n\
                    %t = \"pcode.bool\"(%d) : (i8) -> i1\n\
                    cf.cond_br %t, ^out, ^again(%next : i64)\n^out:\n";
        [
            start,
            "cf.br ^again(%start : i64)\n^again(%p: i64):\n".into(),
            store("p", "zero", 32),
            number("step", by as u64, 64),
            sum("next", "int_add", ["p", "step"]),
            stop,
            test.into(),
            back(&["rax"]),
        ]
    }

    /// How a loop begins that is entered on two ways, with a value on each.
    fn entered([one, other]: [&str; 2]) -> String {
        format!(
            "%e = \"pcode.bool\"(%rdx) : (i64) -> i1\n\
             cf.cond_br %e, ^again(%{one} : i64), ^too\n^too:\n\
             cf.br ^again(%{other} : i64)\n^again(%p: i64):\n"
        )
    }

    /// The start and the stop of a walk as numbers.
    fn numbers(ends: [u64; 2]) -> [String; 2] {
        [number("start", ends[0], 64), number("stop", ends[1], 64)]
    }

    /// The same as addresses in an object.
    fn named(object: (&str, u64), ends: [u64; 2]) -> [String; 2] {
        [
            part("start", ends[0], object),
            part("stop", ends[1], object),
        ]
    }

    #[test]
    fn the_end_of_a_walk_is_counted_from_where_it_began() {
        // Up to where another object begins, which the code makes as well, and
        // however the two are compared.
        let (counts, ends) = (("counts", 40), [COUNTS, LIMIT]);
        for test in ["equal", "notequal", "less", "lessequal"] {
            let up =
                |ends| walk(ends, 4).map(|line| line.replace("int_equal", &format!("int_{test}")));
            assert_named(
                &program(&ends),
                &up(numbers(ends)),
                &up(named(counts, ends)),
            );
        }
        // A walk down ends before the start.
        for (object, ends) in [
            (counts, [LIMIT - 4, COUNTS - 4]),
            (("table", 64), [TABLE + 60, TABLE - 64]),
        ] {
            let wanted = walk(named(object, ends), -4);
            assert_named(&program(&ends[..1]), &walk(numbers(ends), -4), &wanted);
        }
        // Then the start of a text is no text of its own.
        let ends = [TEXTS + 9, TEXTS + 17];
        let wanted = walk(named(("DAT_00102000", 0x1000), ends), 1);
        assert_named(&program(&ends[..1]), &walk(numbers(ends), 1), &wanted);
    }

    #[test]
    fn a_walk_may_end_before_the_memory_begins() {
        const FIRST: Facts<'_> = Facts {
            segments: &[WRITABLE],
            ..FACTS
        };
        let ends = [LIMIT - 4, COUNTS - 4];
        let known = laid_out(FIRST, &ends[..1]);
        let wanted = walk(named(("counts", 40), ends), -4);
        assert_named(&known, &walk(numbers(ends), -4), &wanted);
    }

    #[test]
    fn a_walk_may_begin_at_the_end_of_its_object() {
        let ends = [LIMIT, COUNTS - 4];
        let [start, stop] = named(("counts", 40), ends);
        let [_, number] = numbers(ends);
        let given = walk([start.clone(), number], -4);
        assert_named(&program(&[]), &given, &walk([start, stop], -4));
    }

    #[test]
    fn a_number_that_ends_no_walk_is_left_alone() {
        for (object, ends) in [
            // It is after the object, or too far before it.
            (("counts", 40), [LIMIT - 4, COUNTS + 60]),
            (("table", 64), [TABLE + 60, TABLE - 68]),
        ] {
            let [[start, _], [_, stop]] = [named(object, ends), numbers(ends)];
            let given = walk(numbers(ends), -4);
            assert_named(&program(&ends[..1]), &given, &walk([start, stop], -4));
        }
        // A walk that may begin anywhere, and one with steps of any length.
        let ends = [LIMIT - 4, COUNTS - 4];
        let [[start, _], [_, stop]] = [named(("counts", 40), ends), numbers(ends)];
        for (at, line) in [
            (1, entered(["start", "rdi"])),
            (4, sum("next", "int_add", ["p", "rsi"])),
        ] {
            let [mut given, mut wanted] =
                [numbers(ends), [start.clone(), stop.clone()]].map(|ends| walk(ends, -4));
            (given[at], wanted[at]) = (line.clone(), line);
            assert_named(&program(&ends[..1]), &given, &wanted);
        }
    }

    #[test]
    fn a_walk_over_one_of_two_objects_ends_with_the_one_before_the_number() {
        let other = part("other", TABLE, ("table", 64));
        let [given, wanted] = [
            numbers([COUNTS, LIMIT]),
            named(("counts", 40), [COUNTS, LIMIT]),
        ]
        .map(|[start, stop]| {
            let mut lines = walk([start + &other, stop], 4);
            lines[1] = entered(["start", "other"]);
            lines
        });
        assert_named(&program(&[COUNTS]), &given, &wanted);
    }

    #[test]
    fn a_walk_begins_at_an_address() {
        let ends = [
            number("start", TABLE + 8, 64),
            part("start", TABLE + 8, ("table", 64)),
        ];
        let from = |start: &String| walk([start.clone(), load("stop", "rsi", 64)], 4);
        let [given, wanted] = ends.each_ref().map(from);
        assert_named(&program(&[TABLE]), &given, &wanted);
        // The code makes no address before it in the same object.
        assert_named(&program(&[COUNTS]), &given, &given);
        // The loop is entered through another block.
        let through = "cf.br ^first(%start : i64)\n^first(%q: i64):\n\
                       cf.br ^again(%q : i64)\n^again(%p: i64):\n";
        let [later, named] = [given.clone(), wanted].map(|mut lines| {
            lines[1] = through.into();
            lines
        });
        assert_named(&program(&[TABLE]), &later, &named);
        // This one only counts.
        let mut counts = given;
        counts[2] = store("rsi", "p", 64);
        assert_named(&program(&[TABLE]), &counts, &counts);
    }

    #[test]
    fn a_loop_that_is_handed_an_address_twice_walks_with_one_of_the_two() {
        let ends = [
            number("start", TABLE + 8, 64),
            part("start", TABLE + 8, ("table", 64)),
        ];
        for taken in ["%p: i64, %k: i64", "%k: i64, %p: i64"] {
            let [given, wanted] = ends.each_ref().map(|start| {
                let mut lines = walk([start.clone(), load("stop", "rsi", 64)], 4);
                lines[1] = format!("cf.br ^again(%start, %start : i64, i64)\n^again({taken}):\n");
                lines[6] = lines[6].replace("%next : i64", "%next, %next : i64, i64");
                lines
            });
            assert_named(&program(&[TABLE]), &given, &wanted);
        }
    }

    #[test]
    fn a_loop_is_handed_one_address_on_all_ways() {
        // Before that something is done with it as a number.
        let mixed = sum("x", "int_xor", ["rdi", "n"]) + &store("rsi", "x", 64);
        let begun = |start: String, handed| {
            let mut lines = walk([start + &mixed, load("stop", "rsi", 64)], 4);
            lines[1] = entered([handed, handed]);
            lines
        };
        let number = number("n", TABLE + 8, 64);
        let name = part("start", TABLE + 8, ("table", 64)) + &number;
        let given = begun(number, "n");
        assert_named(&program(&[TABLE]), &given, &begun(name, "start"));
    }

    #[test]
    fn an_address_that_is_kept_has_a_name_where_the_code_makes_it() {
        let [number, name] = [
            number("a", TABLE + 8, 64),
            part("a", TABLE + 8, ("table", 64)),
        ];
        let kept = |a: &String| [a.clone(), back(&["a"])];
        assert_named(&program(&[TABLE + 8]), &kept(&number), &kept(&name));
        // It may be any number where the code makes another address.
        assert_named(&program(&[TABLE]), &kept(&number), &kept(&number));
        // Then it is counted from that where something is added to it.
        let added = |a: &String| [a.clone(), sum("s", "int_add", ["rdi", "a"]), back(&["s"])];
        assert_named(&program(&[TABLE]), &added(&number), &added(&name));
        assert_named(&program(&[COUNTS]), &added(&number), &added(&number));
    }

    #[test]
    fn what_is_kept_may_be_a_text_or_too_narrow_for_an_address() {
        let known = program(&[TABLE, TEXTS + 9]);
        let kept = |a| [a, back(&["a"])];
        let wanted = kept(text("a", TEXTS + 9, "no items"));
        assert_named(&known, &kept(number("a", TEXTS + 9, 64)), &wanted);
        let half = [number("a", TABLE, 32), back(&["a: i32"])];
        assert_named(&known, &half, &half);
    }

    #[test]
    fn what_items_are_counted_from_is_an_address() {
        let [number, name] = [
            number("a", TABLE + 8, 64),
            part("a", TABLE + 8, ("table", 64)),
        ];
        let kept = |a: &String, of| [a.clone(), item("at", of, 4), back(&["at"])];
        let (base, index) = (["a", "rdi"], ["rdi", "a"]);
        assert_named(&program(&[]), &kept(&number, base), &kept(&name, base));
        // The index may be any number, unless the code makes it.
        let given = kept(&number, index);
        assert_named(&program(&[]), &given, &given);
        assert_named(&program(&[TABLE + 8]), &given, &kept(&name, index));
    }

    #[test]
    fn a_number_that_is_read_at_somewhere_may_be_a_number_elsewhere() {
        let rest = |at| [load("v", at, 64), back(&["v"])];
        let stored = [number("a", TABLE + 8, 64), store("rdi", "a", 64)];
        let given = [&stored[..], &rest("a")].concat();
        let name = part("n", TABLE + 8, ("table", 64));
        let wanted = [&stored[..], &[name], &rest("n")].concat();
        assert_named(&program(&[]), &given, &wanted);
    }

    /// Whether a value is this one.
    fn compared(value: &str, with: String) -> String {
        let test = format!("%d = \"pcode.int_equal\"(%{value}, %with) : (i64, i64) -> i8\n");
        with + &test + &back(&["d: i8"])
    }

    #[test]
    fn what_any_value_is_compared_with_ends_nothing() {
        let given = [compared("rdi", number("with", LIMIT, 64))];
        let wanted = [compared("rdi", part("with", LIMIT, ("limit", 4)))];
        assert_named(&program(&[LIMIT]), &given, &wanted);
        // The code does not make this address of a text, so it is a number.
        let given = [compared("rdi", number("with", TEXTS + 9, 64))];
        assert_named(&program(&[]), &given, &given);
    }

    #[test]
    fn an_end_is_known_by_what_the_other_side_is_worked_out_from() {
        for at in [
            sum("at", "int_add", ["a", "rdi"]),
            item("at", ["a", "rdi"], 4),
            field("at", "a", 8),
        ] {
            let counts = ("counts", 40);
            let begun = part("a", COUNTS, counts) + &at;
            let given = [begun.clone(), compared("at", number("with", LIMIT, 64))];
            let wanted = [begun, compared("at", part("with", LIMIT, counts))];
            assert_named(&program(&[]), &given, &wanted);
        }
    }

    /// Two texts of one object, named `%a` and `%b`, and what is stored besides:
    /// what `rest` does with the first. Something else is named between them.
    fn two_texts([a, b]: [String; 2], rest: &str) -> [String; 8] {
        let stores = ["a", "c", "b"].map(|name| store("rdi", name, 64)).concat();
        [
            a,
            part("c", COUNTS, ("counts", 40)),
            b,
            stores,
            sum("e", "int_xor", ["rsi", "a"]),
            rest.into(),
            call("f", "f", "e"),
            back(&["f"]),
        ]
    }

    #[test]
    fn the_texts_of_one_object_have_places_where_one_is_compared() {
        let whole = ("DAT_00102000", 0x1000);
        let placed = [part("a", TEXTS, whole), part("b", TEXTS + 9, whole)];
        let texts = [
            text("a", TEXTS, "%d items"),
            text("b", TEXTS + 9, "no items"),
        ];
        let equal = "%d = \"pcode.int_equal\"(%rsi, %a) : (i64, i64) -> i8\n".to_owned();
        let less = sum("d", "int_sub", ["rsi", "a"]);
        let known = program(&[]);
        for rest in [equal + &store("rdi", "d", 8), less + &store("rdi", "d", 64)] {
            let given = two_texts(texts.clone(), &rest);
            assert_named(&known, &given, &two_texts(placed.clone(), &rest));
            // One text alone may be anywhere.
            let alone = two_texts([texts[0].clone(), number("b", 9, 64)], &rest);
            assert_named(&known, &alone, &alone);
        }
        // Nothing here tells where they are.
        let given = two_texts(texts, "");
        assert_named(&known, &given, &given);
    }
}

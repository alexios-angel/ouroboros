//! What is in memory when the program starts, as C writes it.
//!
//! A number is written as one, a text as a text, and an address as the address
//! of what is there. So the data holds together wherever a compiler puts it.

use std::fmt::Write as _;

use ouro_ir::Context;
use ouro_ir::objects::Object;
use ouro_print::{Language, Names as _, fitting, quote, write_number, write_type};
use ouro_program::Pointer;
use ouro_tree::{Tree, Ty};

use super::mentions::{Found, Global, Mentions, is_number};
use crate::body::Refers;
use crate::ground::Ground;
use crate::known::{Nearby, Surveyed};
use crate::limits::Shelf;

/// How many letters a line has at most, where that can be helped.
const WIDTH: usize = 96;

/// What stands before each line of something that has several.
const INDENT: &str = "    ";

/// Bytes that are to be a text start with at least so many letters.
const SURELY_TEXT: usize = 4;

/// The data of a program.
pub(crate) struct Data<'a> {
    known: &'a Surveyed<'a>,
    /// What a function refers to: there is none here that asks.
    refers: Refers,
    /// A tree of nothing, whose types are the numbers.
    numbers: Tree,
    /// Place for what it writes.
    place: &'a Shelf,
}

/// What the loader puts into memory before the program starts.
enum Held<'a> {
    /// The address of something, and how many bytes past its start.
    Address(Target<'a>, i64),
    /// What this function gives back when the loader calls it.
    Chosen(u64),
}

/// Something that has an address.
enum Target<'a> {
    /// A function of the program, by where it starts.
    Function(u64),
    /// What a library has by this name.
    Outside(&'a str),
    /// A text, by where it starts.
    Text(u64),
    Global(Object),
}

impl<'a> Data<'a> {
    pub fn of(known: &'a Surveyed<'a>, place: &'a Shelf) -> Self {
        Self {
            known,
            refers: Refers::default(),
            numbers: Tree::default(),
            place,
        }
    }

    pub const fn ground(&self) -> &'a Ground<'a> {
        self.known.ground
    }

    /// How many bytes an address has.
    fn word(&self) -> usize {
        self.ground().target.machine.pointer_size as usize
    }

    /// What something starts as, as far as the file has it. Zeros follow.
    fn bytes(&self, global: Global) -> &'a [u8] {
        let bytes = self.ground().program.bytes_at(global.address);
        let size = usize::try_from(global.size).unwrap_or(usize::MAX);
        &bytes[..bytes.len().min(size)]
    }

    /// The number of so many bytes that starts with these. The others are
    /// zero.
    fn number(&self, bytes: &[u8], width: usize) -> u128 {
        let mut whole = [0; 16];
        whole[..bytes.len()].copy_from_slice(bytes);
        let whole = &mut whole[..width];
        if !self.ground().target.conventions.memory_bigendian {
            whole.reverse();
        }
        let add = |number: u128, byte: &u8| number << 8 | u128::from(*byte);
        whole.iter().fold(0, add)
    }

    /// The places in something that have room for an address, by how many bytes
    /// into it they are.
    fn places(&self, global: Global) -> impl Iterator<Item = usize> {
        let word = self.word();
        let first = global.address.next_multiple_of(word as u64) - global.address;
        let size = self.bytes(global).len();
        let has_room = !is_number(global.size) || global.size == word as u64;
        let places = (first as usize..size).step_by(word);
        places.take_while(move |place| has_room && place + word <= size)
    }

    /// The addresses in something, each with how many bytes into it that is.
    fn held_in(&self, global: Global) -> impl Iterator<Item = (usize, Held<'a>)> {
        let is_even = global.address.is_multiple_of(self.word() as u64);
        let places = self.places(global).take_while(move |_| is_even);
        places.filter_map(move |at| Some((at, self.held_at(global.address + at as u64)?)))
    }

    /// How many addresses there are in something that starts between two words.
    /// It has no numbers that they could be.
    // ponytail: they are lost. Have such a thing start at the word before it if
    // a program has many of them.
    fn lost(&self, global: Global) -> usize {
        let is_even = global.address.is_multiple_of(self.word() as u64);
        let places = self.places(global).take_while(|_| !is_even);
        let held = places.filter_map(|at| self.held_at(global.address + at as u64));
        held.count()
    }

    /// The address that is at a place when the program starts.
    fn held_at(&self, place: u64) -> Option<Held<'a>> {
        let program = self.ground().program;
        match program.pointer_at(place) {
            Some(Pointer::Address(address)) => self.what_is_at(address),
            Some(Pointer::Import(import)) => {
                Some(Held::Address(Target::Outside(&import.name), import.added))
            }
            Some(Pointer::Chosen(chooser)) => Some(Held::Chosen(chooser)),
            // The loader has to know each address in a program that moves.
            None if self.ground().moves() => None,
            // ponytail: in any other, a number that is an address by chance is
            // taken for one. Ask for a second sign where a program at low
            // addresses comes up.
            None => {
                let word = program.bytes_at(place).get(..self.word())?;
                self.what_is_at(self.number(word, word.len()) as u64)
            }
        }
    }

    /// What is at an address. None where the program has nothing.
    fn what_is_at(&self, address: u64) -> Option<Held<'a>> {
        let past = |start: u64| address.wrapping_sub(start).cast_signed();
        if address == 0 {
            return None;
        }
        if let Some(start) = self.function_around(address) {
            return Some(Held::Address(Target::Function(start), past(start)));
        }
        if self.text_at(address).is_some() {
            return Some(Held::Address(Target::Text(address), 0));
        }
        let objects = &self.known.objects;
        let whole = objects.ended_at(address);
        let whole = whole.or_else(|| objects.object_at(address))?;
        // What follows a function and has no use is of that.
        let is_code = self.ground().functions.is_start(whole.address);
        let target = if is_code {
            Target::Function(whole.address)
        } else if let Some((name, _)) = self.ground().borrowed(whole.address) {
            Target::Outside(name)
        } else {
            Target::Global(whole)
        };
        Some(Held::Address(target, past(whole.address)))
    }

    /// The function that starts at an address, or that has it in its code.
    fn function_around(&self, address: u64) -> Option<u64> {
        let ground = self.ground();
        let starts = ground.functions.starts();
        let start = *starts[..starts.partition_point(|start| *start <= address)].last()?;
        let is_inside = || ground.is_code(address) && ground.extent(start).contains(&address);
        (start == address || is_inside()).then_some(start)
    }

    /// The text at an address, by the same rule as for one in the code.
    fn text_at(&self, address: u64) -> Option<String> {
        let known = &Nearby {
            known: self.known,
            refers: &self.refers,
            calls: &[],
        };
        let context = Context {
            known,
            conventions: &self.ground().target.conventions,
            entry: 0,
        };
        context.text_at(address)
    }

    /// Settle what something is written as, and find what it names.
    pub fn look_into(&self, global: &mut Global) -> Mentions {
        let mut found = Found::default();
        let mut has_addresses = false;
        for (_, held) in self.held_in(*global) {
            has_addresses = true;
            match held {
                Held::Address(Target::Function(start), _) => found.function(start, self.ground()),
                Held::Address(Target::Outside(name), _) => found.outside(name),
                Held::Address(Target::Global(whole), _) => found.global(whole),
                Held::Address(Target::Text(_), _) | Held::Chosen(_) => {}
            }
        }
        global.holds = Some(self.elements(*global, has_addresses));
        found.mentions(self.ground())
    }

    /// The type that the elements of something are written as.
    fn elements(&self, global: Global, has_addresses: bool) -> Ty {
        if has_addresses {
            return Ty::unsigned(8 * self.word() as u32);
        }
        if is_number(global.size) {
            return Ty::unsigned(8 * global.size as u32);
        }
        let taken_for = global.holds.filter(|_| self.letters(global).is_none());
        let taken_for = taken_for.filter(|ty| self.is_row_of(global, *ty));
        taken_for.unwrap_or(Ty::BYTE)
    }

    /// Whether something can be written as numbers of a type. C has no constant
    /// for an infinity.
    fn is_row_of(&self, global: Global, ty: Ty) -> bool {
        let width = width_of(ty);
        let mut numbers = self.bytes(global).chunks(width);
        let has_constant = |number: u128| match ty.real_bits() {
            Some(32) => f32::from_bits(number as u32).is_finite(),
            Some(_) => f64::from_bits(number as u64).is_finite(),
            None => true,
        };
        global.address.is_multiple_of(width as u64)
            && numbers.all(|part| has_constant(self.number(part, width)))
    }

    /// The text that something is up to the zeros at its end, with others
    /// behind it.
    fn letters(&self, global: Global) -> Option<&'a str> {
        let bytes = self.bytes(global);
        let first = bytes.iter().take_while(|byte| is_readable(**byte)).count();
        if first < SURELY_TEXT || is_number(global.size) {
            return None;
        }
        let text = &bytes[..filled(bytes)];
        let is_text = text.iter().all(|byte| *byte == 0 || is_readable(*byte));
        let is_ended = (text.len() as u64) < global.size;
        str::from_utf8(text).ok().filter(|_| is_text && is_ended)
    }

    /// Whether something stays as it is defined. What is sealed before the program
    /// starts, the loader has written. A program that needs no loader does both
    /// itself. What a function chooses then is not known here, whoever seals it.
    fn is_constant(&self, global: Global) -> bool {
        let program = self.ground().program;
        let has_loader = !program.imports().is_empty();
        let segment = program.segment_at(global.address);
        let mut held = self.held_in(global);
        segment.is_some_and(|segment| !segment.writable || segment.sealed && has_loader)
            && !held.any(|(_, held)| matches!(held, Held::Chosen(_)))
    }

    /// How something is declared, after a word such as `static `.
    pub fn declaration(&self, word: &str, global: Global) -> String {
        let ty = global.holds.unwrap_or(Ty::BYTE);
        let is_constant = self.is_constant(global);
        let mut out = word.to_owned() + if is_constant { "const " } else { "" };
        write_type(&self.numbers, ty, &mut out);
        out.push(' ');
        self.ground().global(global.address, &mut out);
        if !is_number(global.size) {
            let count = global.size.div_ceil(width_of(ty) as u64);
            // Writing to a string never fails.
            let _ = write!(out, "[{count}]");
        }
        out
    }

    /// How something is defined, with what it starts as if that is not zero.
    /// Nothing where there is no place for it.
    pub fn definition(&self, word: &str, global: Global) -> String {
        let mut out = self.declaration(word, global);
        if !self.place.takes(out.len()) {
            return String::new();
        }
        if let Some(text) = self.letters(global) {
            put_text(&mut out, text);
        } else {
            self.row(global).put(&mut out, is_number(global.size));
        }
        out.push(';');
        let lost = self.lost(global);
        if lost != 0 {
            // Writing to a string never fails.
            let _ = write!(out, " /* It lacks {lost} addresses. */");
        }
        out
    }

    /// The numbers and the addresses in something, without the zeros at its
    /// end, as far as there is place for them.
    fn row(&self, global: Global) -> Row {
        let ty = global.holds.unwrap_or(Ty::BYTE);
        let width = width_of(ty);
        let held: Vec<_> = self.held_in(global).collect();
        let last = held.last().map_or(0, |(at, _)| at + 1);
        let bytes = self.bytes(global);
        let bytes = &bytes[..filled(bytes).max(last)];
        let mut held = held.iter().peekable();
        let mut row = Row::default();
        for (at, part) in (0..).step_by(width).zip(bytes.chunks(width)) {
            let line = row.line;
            row.add(|out| match held.next_if(|held| held.0 == at) {
                Some((_, held)) => self.put_held(held, out),
                None => put_number(self.number(part, width), ty, out),
            });
            if row.line != line && !self.place.takes(row.line - line) {
                break;
            }
        }
        self.place.takes(row.text.len() - row.line);
        row
    }

    /// Write what the loader puts into memory, as a number.
    fn put_held(&self, held: &Held<'_>, out: &mut String) {
        match held {
            Held::Address(target, past) => {
                self.put_address(target, out);
                let sign = if *past < 0 { '-' } else { '+' };
                if *past != 0 {
                    // Writing to a string never fails.
                    let _ = write!(out, " {sign} {}", past.unsigned_abs());
                }
            }
            Held::Chosen(chooser) => {
                out.push_str("0 /* chosen by ");
                self.ground().function(*chooser, out);
                out.push_str(" */");
            }
        }
    }

    fn put_address(&self, target: &Target<'_>, out: &mut String) {
        // Writing to a string never fails.
        let _ = write!(out, "(uint{}_t)", 8 * self.word());
        match target {
            Target::Function(start) => self.ground().function(*start, out),
            Target::Outside(name) => {
                out.push('&');
                out.push_str(&fitting(name, Language::C));
            }
            Target::Text(start) => quote(out, &self.text_at(*start).unwrap_or_default()),
            Target::Global(whole) => {
                out.push_str(if is_number(whole.size) { "&" } else { "" });
                self.ground().global(whole.address, out);
            }
        }
    }
}

/// Numbers one after the other, in lines.
#[derive(Default)]
struct Row {
    text: String,
    /// Where its last line starts.
    line: usize,
}

impl Row {
    /// Add a number.
    fn add(&mut self, write: impl FnOnce(&mut String)) {
        let start = self.text.len();
        write(&mut self.text);
        if start == 0 {
            return;
        }
        let is_full = INDENT.len() + self.text.len() - self.line + ", ,".len() > WIDTH;
        self.text.insert_str(start, ", ");
        if is_full {
            self.text.replace_range(start + 1..start + 2, "\n    ");
            self.line = start + ",\n    ".len();
        }
    }

    /// Write them as what something starts as.
    fn put(&self, out: &mut String, is_number: bool) {
        let is_short = out.len() + self.text.len() + " = {};".len() <= WIDTH;
        let [before, after] = match (is_number, is_short) {
            _ if self.text.is_empty() => return,
            (true, _) => [" = ", ""],
            (_, true) => [" = {", "}"],
            _ => [" = {\n    ", ",\n}"],
        };
        for part in [before, &self.text, after] {
            out.push_str(part);
        }
    }
}

/// Write the number of an element.
fn put_number(number: u128, ty: Ty, out: &mut String) {
    write_number(out, number, ty).expect("only what has a constant is written as this type");
}

/// Write a text as what something starts as, one line for each of the text if
/// it does not fit into one.
fn put_text(out: &mut String, text: &str) {
    let declared = out.len();
    out.push_str(" = ");
    quote(out, text);
    if out.len() < WIDTH {
        return;
    }
    out.truncate(declared);
    out.push_str(" =");
    for line in text.split_inclusive(['\n', '\0']) {
        out.push('\n');
        out.push_str(INDENT);
        quote(out, line);
    }
}

/// How many bytes a number of a type has.
fn width_of(ty: Ty) -> usize {
    ty.bytes().unwrap_or(1) as usize
}

/// How many bytes there are up to the last that is not zero.
fn filled(bytes: &[u8]) -> usize {
    let last = bytes.iter().rposition(|byte| *byte != 0);
    last.map_or(0, |last| last + 1)
}

const fn is_readable(byte: u8) -> bool {
    matches!(byte, b' '..=b'~' | b'\n' | b'\t')
}

#[cfg(test)]
mod tests {
    use ouro_ir::objects::Reference;
    use ouro_program::Program;

    use super::*;
    use crate::ground::Functions;
    use crate::testing::{CODE, CONSTANTS, corpus, ground, named, relinked, target, unseen};
    use crate::whole::Looked;

    /// Ask the data of a program of which nothing was looked at.
    fn look<Given>(ground: &Ground<'_>, ask: impl FnOnce(&Data<'_>) -> Given) -> Given {
        look_within(&Shelf::new(u64::MAX), ground, ask)
    }

    /// The same where there is place only for so much.
    fn look_within<Given>(
        place: &Shelf,
        ground: &Ground<'_>,
        ask: impl FnOnce(&Data<'_>) -> Given,
    ) -> Given {
        let looks = ground.functions.starts().iter().map(|_| None).collect();
        Looked::of(ground, looks, |looked| ask(&Data::of(looked.known, place)))
    }

    /// How such a program defines something.
    fn definition(ground: &Ground<'_>, word: &str, mut global: Global) -> String {
        look(ground, |data| {
            data.look_into(&mut global);
            data.definition(word, global)
        })
    }

    /// That code takes an address.
    const fn taken(address: u64) -> Reference {
        Reference {
            is_taken: true,
            ..named(address)
        }
    }

    /// How a program with these constants defines what is at some places among
    /// them, each with its size and with what somebody takes its numbers for.
    /// Its code takes the address of each.
    fn defined(constants: &[u8], places: &[(u64, u64, Option<Ty>)]) -> Vec<String> {
        let mut ground = ground(constants);
        let begun = places.iter().map(|place| taken(CONSTANTS + place.0));
        ground.named = begun.collect();
        let globals = places.iter().map(|(at, size, holds)| Global {
            address: CONSTANTS + at,
            size: *size,
            holds: *holds,
        });
        globals
            .map(|global| definition(&ground, "static ", global))
            .collect()
    }

    fn bytes(words: &[u64]) -> Vec<u8> {
        words.iter().flat_map(|word| word.to_le_bytes()).collect()
    }

    #[test]
    fn what_there_is_no_place_for_is_not_made() {
        let (ground, place) = (ground(&bytes(&[CODE; 1000])), Shelf::new(1000));
        let mut table = Global {
            address: CONSTANTS,
            size: 8000,
            holds: None,
        };
        let [text, next] = look_within(&place, &ground, |data| {
            data.look_into(&mut table);
            [(); 2].map(|()| data.definition("", table))
        });
        assert!((1000..1200).contains(&text.len()), "{text}");
        assert_eq!(next, "");
        // What fits into one line counts as well, all but the ` = ` and the `;`.
        let place = Shelf::new(1000);
        table.size = 8;
        let text = look_within(&place, &ground, |data| data.definition("", table));
        assert!(!place.takes(1001 - (text.len() - 4)), "{text}");
    }

    #[test]
    fn numbers_are_written_as_what_they_are_taken_for() {
        let constants = [1, 2, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 7, 0, 0, 0, 0, 0, 0, 0];
        let written = |size, ty| defined(&constants, &[(0, size, ty)]).remove(0);
        let start = "static const";
        let bytes =
            format!("{start} uint8_t DAT_00002000[16] = {{1, 2, 0, 0, 255, 255, 255, 255, 7}};");
        assert_eq!(written(16, None), bytes);
        let whole = |bits, signed| written(16, Some(Ty::int(bits, signed)));
        let words = format!("{start} uint32_t DAT_00002000[4] = {{513, 0xffffffff, 7}};");
        assert_eq!(whole(32, false), words);
        let words = format!("{start} int32_t DAT_00002000[4] = {{513, -1, 7}};");
        assert_eq!(whole(32, true), words);
        // The last one is not all there.
        let words = format!("{start} uint32_t DAT_00002000[3] = {{513, 0xffffffff, 7}};");
        assert_eq!(written(9, Some(Ty::unsigned(32))), words);
        // One number has the size it has, whoever takes a part of it.
        let word = format!("{start} uint32_t DAT_00002000 = 513;");
        assert_eq!(written(4, Some(Ty::unsigned(16))), word);
        // Of what is zero nothing is said.
        let zero = defined(&constants, &[(9, 3, None)]).remove(0);
        assert_eq!(zero, format!("{start} uint8_t DAT_00002009[3];"));
    }

    #[test]
    fn a_number_with_a_fraction_needs_a_constant() {
        let float = |numbers: [f32; 3]| {
            let bytes: Vec<u8> = numbers.iter().flat_map(|one| one.to_le_bytes()).collect();
            defined(&bytes, &[(0, 12, Some(Ty::real(32)))]).remove(0)
        };
        let written = "static const float DAT_00002000[3] = {0.5f, -1.0f};";
        assert_eq!(float([0.5, -1.0, 0.0]), written);
        let written = "static const uint8_t DAT_00002000[12] = {0, 0, 0, 0, 0, 0, 128, 127};";
        assert_eq!(float([0.0, f32::INFINITY, 0.0]), written);
        let double = bytes(&[0.1_f64.to_bits(), 0]);
        let double = defined(&double, &[(0, 16, Some(Ty::real(64)))]).remove(0);
        assert_eq!(double, "static const double DAT_00002000[2] = {0.1};");
        let endless = bytes(&[f64::INFINITY.to_bits(), 0]);
        let endless = defined(&endless, &[(0, 16, Some(Ty::real(64)))]).remove(0);
        assert!(endless.starts_with("static const uint8_t "), "{endless}");
        // No number starts there.
        let odd = defined(&[7; 24], &[(4, 16, Some(Ty::real(64)))]).remove(0);
        assert!(
            odd.starts_with("static const uint8_t DAT_00002004[16] = {7, "),
            "{odd}"
        );
    }

    #[test]
    fn a_text_is_written_as_one() {
        let written = |bytes: &[u8]| defined(bytes, &[(0, bytes.len() as u64, None)]).remove(0);
        let start = "static const uint8_t DAT_00002000";
        assert_eq!(
            written(b"line\n\0\0\0\0"),
            format!("{start}[9] = \"line\\n\";")
        );
        let two = written(b"four\0a\0\0\0");
        assert_eq!(two, format!("{start}[9] = \"four\\000a\";"));
        // One number has no letters, and letters are no numbers.
        assert_eq!(
            defined(b"letters\0", &[(0, 8, None)]),
            ["static const uint64_t DAT_00002000 = 0x7372657474656c;"]
        );
        let taken = defined(b"text\0\0\0\0\0\0\0\0", &[(0, 12, Some(Ty::unsigned(32)))]);
        assert_eq!(taken, [format!("{start}[12] = \"text\";")]);
        // It is too short, does not end, or is something else behind the start.
        for bytes in [&b"two\0\0"[..], b"no end", b"start\0\x01\0\0"] {
            assert!(written(bytes).contains("] = {"), "{bytes:?}");
        }
        let long = written(&[&b"first line\n"[..], &[b'a'; 70], b"\0b\0"].concat());
        let lines = [
            "\"first line\\n\"",
            &format!("\"{}\\x00\"", "a".repeat(70)),
            "\"b\"",
        ];
        assert_eq!(
            long,
            format!("{start}[84] =\n    {};", lines.join("\n    "))
        );
    }

    #[test]
    fn an_address_is_written_as_that_of_what_is_there() {
        let at = |place| CONSTANTS + place;
        let inside = CODE + 0x804;
        let table = [
            CODE + 0x800,
            inside,
            5,
            at(72),
            at(88),
            at(92),
            at(96),
            at(102),
            0,
        ];
        let behind = [
            &b"some text\0\0\0\0\0\0\0"[..],
            &[1, 0, 0, 0, 2, 0, 0, 0],
            &[3; 12],
        ];
        let constants = [bytes(&table), behind.concat()].concat();
        let places = [(0, 72), (72, 16), (88, 4), (92, 4), (96, 12)];
        let written = defined(&constants, &places.map(|(at, size)| (at, size, None)));
        let wanted = "\
static const uint64_t DAT_00002000[9] = {
    (uint64_t)FUN_00001800, (uint64_t)FUN_00001800 + 4, 5, (uint64_t)\"some text\",
    (uint64_t)&DAT_00002058, (uint64_t)&DAT_0000205c, (uint64_t)DAT_00002060,
    (uint64_t)DAT_00002060 + 6,
};";
        assert_eq!(written[0], wanted);
    }

    #[test]
    fn an_address_between_two_words_is_missed() {
        let constants = [&[0; 8][..], &bytes(&[CODE, CODE]), &[9; 4]].concat();
        let written = defined(&constants, &[(4, 24, None), (8, 8, None), (12, 4, None)]);
        assert!(
            written[0].ends_with("\n}; /* It lacks 2 addresses. */"),
            "{}",
            written[0]
        );
        assert_eq!(
            written[1],
            "static const uint64_t DAT_00002008 = (uint64_t)FUN_00001000;"
        );
        assert_eq!(written[2], "static const uint32_t DAT_0000200c;");
        // Half of one is none.
        let cut = defined(&constants, &[(8, 12, None)]).remove(0);
        let wanted = "static const uint64_t DAT_00002008[2] = {(uint64_t)FUN_00001000, 0x1000};";
        assert_eq!(cut, wanted);
    }

    #[test]
    fn nothing_is_at_zero() {
        let mut ground = ground(&bytes(&[0, CODE]));
        ground.functions = Functions::new(vec![0, CODE]);
        let written = definition(&ground, "", global(CONSTANTS, 16));
        let wanted = "const uint64_t DAT_00002000[2] = {0, (uint64_t)FUN_00001000};";
        assert_eq!(written, wanted);
    }

    #[test]
    fn an_address_may_have_four_bytes() {
        let mut target = target();
        target.machine.pointer_size = 4;
        let ground = Ground {
            target: &target,
            ..ground(&bytes(&[CODE << 32 | CODE, CODE]))
        };
        let written = definition(&ground, "", global(CONSTANTS, 12));
        let wanted = "const uint32_t DAT_00002000[3] = {\n    (uint32_t)FUN_00001000, \
                      (uint32_t)FUN_00001000, (uint32_t)FUN_00001000,\n};";
        assert_eq!(written, wanted);
        // C has one number of eight bytes here too, and no room for two in it.
        let one = definition(&ground, "", global(CONSTANTS, 8));
        assert_eq!(one, "const uint64_t DAT_00002000 = 0x100000001000;");
    }

    #[test]
    fn a_row_goes_on_in_the_next_line() {
        let constants: Vec<u8> = (0..200).map(|number| 100 + number % 50).collect();
        let written = defined(&constants, &[(0, 200, None)]).remove(0);
        let mut lines = written.lines();
        assert_eq!(
            lines.next(),
            Some("static const uint8_t DAT_00002000[200] = {")
        );
        assert_eq!(lines.next_back(), Some("};"));
        let numbers = lines.flat_map(|line| {
            assert!(line.starts_with("    ") && line.ends_with(',') && line.len() <= WIDTH);
            line.split_terminator(',')
                .map(|number| number.trim().parse().unwrap())
        });
        assert_eq!(numbers.collect::<Vec<u8>>(), constants);
    }

    /// Something that nobody has taken for anything yet.
    const fn global(address: u64, size: u64) -> Global {
        Global {
            address,
            size,
            holds: None,
        }
    }

    /// How a program of the corpus defines the first word that the loader fills
    /// in such a way.
    fn filled_in(name: &str, is_wanted: fn(&Pointer<'_>) -> bool) -> String {
        let bytes = corpus(name);
        let program = Program::read(&bytes).unwrap();
        let mut words = program.segments().iter().flat_map(|segment| {
            let first = segment.start.next_multiple_of(8);
            (first..segment.start + segment.size).step_by(8)
        });
        let is_it = |word: &u64| program.pointer_at(*word).as_ref().is_some_and(is_wanted);
        let place = words.find(is_it).unwrap();
        definition(&unseen(&program), "", global(place, 8))
    }

    #[test]
    fn what_the_loader_puts_somewhere_is_written_too() {
        let imported = filled_in("basic.O2", |held| matches!(held, Pointer::Import(_)));
        assert_eq!(imported, "const uint64_t DAT_00103fc8 = (uint64_t)&strtol;");
        // The file has nothing but zeros there.
        let wanted = |held: &Pointer<'_>| match held {
            Pointer::Import(import) => import.name == "__gmon_start__",
            _ => false,
        };
        let defined = "const uint64_t DAT_00103fe8 = (uint64_t)&__gmon_start__;";
        assert_eq!(filled_in("basic.O2", wanted), defined);
        let chosen = filled_in("basic.static", |held| matches!(held, Pointer::Chosen(_)));
        let wanted = "uint64_t DAT_004aa000 = 0 /* chosen by strcpy_ifunc */;";
        assert_eq!(chosen, wanted);
    }

    #[test]
    fn nobody_may_count_on_the_zero_of_what_is_chosen() {
        // The loader seals it, but asks a function for it first.
        let bytes = relinked(37, 0x1100);
        let program = Program::read(&bytes).unwrap();
        let written = definition(&unseen(&program), "", global(0x10_3FC8, 8));
        let wanted = "uint64_t DAT_00103fc8 = 0 /* chosen by FUN_00101100 */;";
        assert_eq!(written, wanted);
    }

    #[test]
    fn a_library_is_asked_for_an_address_and_a_number() {
        for (added, wanted) in [(16, " + 16;"), (-16, " - 16;")] {
            let bytes = relinked(1, added);
            let program = Program::read(&bytes).unwrap();
            let written = definition(&unseen(&program), "", global(0x10_3FC8, 8));
            let start = "const uint64_t DAT_00103fc8 = (uint64_t)&strtol";
            assert_eq!(written, format!("{start}{wanted}"));
        }
    }

    #[test]
    fn a_number_is_no_address_where_the_loader_has_to_know_each() {
        let mut bytes = corpus("basic.O2");
        // The first thing among its constants, which is no address.
        let start = 0x10_1100_u64;
        bytes[0x2000..0x2008].copy_from_slice(&start.to_le_bytes());
        let program = Program::read(&bytes).unwrap();
        let written = definition(&unseen(&program), "", global(0x10_2000, 8));
        assert_eq!(written, "const uint64_t _IO_stdin_used = 0x101100;");
    }

    #[test]
    fn an_address_may_be_that_of_an_end() {
        let mut bytes = corpus("basic.static");
        // The end of an array, and what is between two functions. A program
        // without a loader writes to all that it seals later.
        let words = [0x4A_9E88_u64, 0x40_19D8];
        let words = words.map(u64::to_le_bytes).concat();
        bytes[0xA_4F80..0xA_4F90].copy_from_slice(&words);
        let program = Program::read(&bytes).unwrap();
        let mut ground = unseen(&program);
        let mut array = global(0x4A_5F80, 24);
        let written = definition(&ground, "", array);
        let start = "uint64_t rfv_0[3] = {(uint64_t)_nl_C + 104, (uint64_t)";
        assert_eq!(written, format!("{start}gcd + 40}};"));
        // The function is one, and nothing in memory.
        let named = look(&ground, |data| data.look_into(&mut array));
        assert_eq!((named.functions.len(), named.globals.len()), (1, 1));
        // Some code reads what is there.
        ground.named = vec![taken(0x40_19D8)];
        let written = definition(&ground, "", array);
        assert_eq!(written, format!("{start}&DAT_004019d8}};"));
    }
}

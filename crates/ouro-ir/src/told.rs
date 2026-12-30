//! What the tests of the passes that name things say is known of a program,
//! and the lines their little functions are made of.

use crate::conventions::Conventions;
use crate::function::Function;
use crate::heritage::simplify_once;
use crate::known::{Context, Known, Referred};
use crate::objects::{Facts, Objects, Segment, Symbol};
use crate::prototype::Signature;
use crate::testing::{printed, x86, x86_function};

/// Where the function at hand is entered.
pub(crate) const ENTRY: u64 = 0x10_0000;
/// Two texts and a number, in memory that is only read.
pub(crate) const TEXTS: u64 = 0x10_2000;
/// Ten numbers of four bytes each that can be written to, one more, and a
/// table of 64 bytes.
pub(crate) const COUNTS: u64 = 0x10_4000;
pub(crate) const LIMIT: u64 = COUNTS + 40;
pub(crate) const TABLE: u64 = 0x10_4040;

/// What a test says is known of a program. What it leaves out is not there.
#[derive(Default)]
pub(crate) struct Told<'a> {
    /// The functions, and where each is entered.
    pub functions: Vec<(u64, &'a str)>,
    pub gives_nothing: Vec<u64>,
    /// What some of them were found to take and give.
    pub found: Vec<(u64, Signature)>,
    pub is_result_read: bool,
    pub is_only_called: bool,
    pub objects: Objects<'a>,
    pub texts: Vec<(u64, &'a str)>,
    /// What some data points at.
    pub held: Vec<u64>,
    /// What the function at hand refers to, and the pages it makes.
    pub data: Vec<(u64, bool)>,
    pub pages: Vec<u64>,
    pub signatures: Vec<(&'a str, Signature)>,
    /// Which argument of which function is a text it reads.
    pub takes_text: Vec<(&'a str, usize)>,
    /// Whether the most significant byte comes first.
    pub is_bigendian: bool,
}

impl Known for Told<'_> {
    fn function_at(&self, address: u64) -> Option<&str> {
        let mut functions = self.functions.iter();
        functions.find(|one| one.0 == address).map(|one| one.1)
    }

    fn function_named(&self, name: &str) -> Option<u64> {
        let mut functions = self.functions.iter();
        functions.find(|one| one.1 == name).map(|one| one.0)
    }

    fn signature_at(&self, entry: u64) -> Option<&Signature> {
        let mut found = self.found.iter();
        found.find(|one| one.0 == entry).map(|one| &one.1)
    }

    fn gives_nothing(&self, entry: u64) -> bool {
        self.gives_nothing.contains(&entry)
    }

    fn is_result_read(&self, _: u64) -> bool {
        self.is_result_read
    }

    fn is_only_called(&self, _: u64) -> bool {
        self.is_only_called
    }

    fn objects(&self) -> &Objects<'_> {
        &self.objects
    }

    fn text_at(&self, address: u64) -> Option<&str> {
        let mut texts = self.texts.iter();
        texts.find(|one| one.0 == address).map(|one| one.1)
    }

    fn is_held(&self, address: u64) -> bool {
        self.held.contains(&address)
    }

    fn referred_by(&self, _: u64) -> Referred<'_> {
        Referred {
            data: &self.data,
            pages: &self.pages,
        }
    }

    fn signature_of(&self, name: &str) -> Option<&Signature> {
        let mut signatures = self.signatures.iter();
        signatures.find(|one| one.0 == name).map(|one| &one.1)
    }

    fn takes_text(&self, name: &str, index: usize) -> bool {
        self.takes_text.contains(&(name, index))
    }
}

pub(crate) const fn symbol(address: u64, size: u64, name: &str) -> Symbol<'_> {
    Symbol {
        address,
        size,
        name,
        is_function: false,
    }
}

const CODE: Segment<'_> = Segment {
    start: ENTRY,
    stop: ENTRY + 0x1000,
    is_writable: false,
    is_executable: true,
    bytes: &[],
};
/// Memory that can be written to.
pub(crate) const WRITABLE: Segment<'_> = Segment {
    start: COUNTS,
    stop: COUNTS + 0x1000,
    is_writable: true,
    is_executable: false,
    ..CODE
};
/// What [`program`] is laid out by.
pub(crate) const FACTS: Facts<'_> = Facts {
    segments: &[
        CODE,
        Segment {
            start: TEXTS,
            stop: TEXTS + 0x1000,
            is_executable: false,
            bytes: b"%d items\0no items\0\x07\0\0\0A\0\x01\0",
            ..CODE
        },
        WRITABLE,
    ],
    symbols: &[
        symbol(COUNTS, 40, "counts"),
        symbol(LIMIT, 4, "limit"),
        symbol(TABLE, 64, "table"),
    ],
    functions: &[],
    references: &[],
    has_pages: false,
    is_in_one_piece: true,
    moves: false,
};
/// The same of a program for a small machine, whose memory begins at 0. Its
/// table is at 0x1000.
pub(crate) const SMALL: Facts<'_> = Facts {
    segments: &[Segment {
        start: 0,
        stop: 0x2000,
        ..WRITABLE
    }],
    symbols: &[symbol(0x1000, 64, "table")],
    ..FACTS
};

/// A program laid out by these facts, where the function at hand makes or
/// reaches these addresses.
pub(crate) fn laid_out<'a>(facts: Facts<'a>, made: &[u64]) -> Told<'a> {
    Told {
        objects: Objects::new(facts),
        data: made.iter().map(|address| (*address, false)).collect(),
        ..Told::default()
    }
}

/// The same of the program with the data above.
pub(crate) fn program(made: &[u64]) -> Told<'static> {
    laid_out(FACTS, made)
}

/// `%name = value`, with so many bits.
pub(crate) fn number(name: &str, value: u64, bits: u32) -> String {
    format!("%{name} = \"pcode.const\"() <{{value = {value} : i{bits}}}> : () -> i{bits}\n")
}

/// `%name = left opcode right`, all of them with 64 bits.
pub(crate) fn sum(name: &str, opcode: &str, [left, right]: [&str; 2]) -> String {
    format!("%{name} = \"pcode.{opcode}\"(%{left}, %{right}) : (i64, i64) -> i64\n")
}

/// `%name = *from`, with so many bits.
pub(crate) fn load(name: &str, from: &str, bits: u32) -> String {
    format!("%{name} = \"pcode.load\"(%{from}) : (i64) -> i{bits}\n")
}

/// `*to = value`, with so many bits.
pub(crate) fn store(to: &str, value: &str, bits: u32) -> String {
    format!("\"pcode.store\"(%{to}, %{value}) : (i64, i{bits}) -> ()\n")
}

/// `%name`: `bits` bits of a value of 64, from the byte that a constant says.
pub(crate) fn cut(name: &str, [value, from]: [&str; 2], bits: u32) -> String {
    format!("%{name} = \"pcode.subpiece\"(%{value}, %{from}) : (i64, i32) -> i{bits}\n")
}

/// `%name = object + offset`, which is this address.
pub(crate) fn part(name: &str, address: u64, (object, size): (&str, u64)) -> String {
    let start = match object {
        "counts" => COUNTS,
        "limit" => LIMIT,
        "table" => TABLE,
        _ => TEXTS,
    };
    let offset = address.wrapping_sub(start) as i64;
    format!(
        "%{name} = \"high.symbol\"() <{{address = {address} : ui64, offset = {offset} : i64, \
         size = {size} : i64, symbol = \"{object}\"}}> : () -> i64\n"
    )
}

/// `%name` is the address of a text.
pub(crate) fn text(name: &str, address: u64, letters: &str) -> String {
    format!(
        "%{name} = \"high.symbol\"() <{{address = {address} : ui64, \
         symbol = \"s_{address:08x}\", text = \"{letters}\"}}> : () -> i64\n"
    )
}

/// `%name = &base[index]`, for items of so many bytes.
pub(crate) fn item(name: &str, [base, index]: [&str; 2], size: u32) -> String {
    format!(
        "%{name} = \"high.array_index\"(%{base}, %{index}) <{{scale = {size} : i64}}> : \
         (i64, i64) -> i64\n"
    )
}

/// `%name = &base->field`, for a field so many bytes from the start.
pub(crate) fn field(name: &str, base: &str, offset: u64) -> String {
    format!(
        "%{name} = \"high.field_access\"(%{base}) <{{offset = {offset} : i64}}> : (i64) -> i64\n"
    )
}

/// `%name = callee(argument)`.
pub(crate) fn call(name: &str, callee: &str, argument: &str) -> String {
    format!("%{name} = \"high.call\"(%{argument}) <{{callee = \"{callee}\"}}> : (i64) -> i64\n")
}

/// `%c = target(argument)`, where the argument has so many bits.
pub(crate) fn call_at(target: u64, argument: &str, bits: u32) -> String {
    let place = "[#pcode.varnode<\"register\", 56, 8>]";
    format!(
        "%c = \"pcode.call\"(%{argument}) <{{target = {target} : ui64, inputs = {place}, \
         outputs = {place}, reals = array<i32: 0>, returns_real}}> : (i{bits}) -> i64\n"
    )
}

/// What is said of a function that gives a result, and nothing more.
pub(crate) fn untold() -> Signature {
    Signature {
        returns: true,
        registers: x86().integers,
        ..Signature::default()
    }
}

/// Name the addresses in a function.
pub(crate) fn name_in(known: &Told<'_>, function: &mut Function, signature: &mut Signature) {
    let context = Context {
        known,
        conventions: &Conventions {
            bigendian: known.is_bigendian,
            memory_bigendian: known.is_bigendian,
            ..x86()
        },
        entry: ENTRY,
    };
    function.name_addresses(&context, signature).unwrap();
}

/// The function of these lines once its addresses have their names, and what
/// is then said of it.
pub(crate) fn named(known: &Told<'_>, lines: &[String]) -> (String, Signature) {
    let (mut function, mut signature) = (x86_function(&lines.concat()), untold());
    name_in(known, &mut function, &mut signature);
    (tidy(function), signature)
}

/// What the one call in the function of these lines carries once the addresses
/// have their names, where it carries a 7 before that.
pub(crate) fn carried_by_call(known: &Told<'_>, lines: &[String]) -> u32 {
    let mut function = x86_function(&lines.concat());
    let call = |function: &Function| {
        let mut ops = function.ops_in_order().into_iter();
        ops.find(|op| function[*op].kind.is_call()).unwrap()
    };
    let before = call(&function);
    function[before].more = 7;
    name_in(known, &mut function, &mut untold());
    function[call(&function)].more
}

/// Check what is left of the function of these lines once its addresses have
/// their names.
pub(crate) fn assert_named(known: &Told<'_>, lines: &[String], wanted: &[String]) {
    let wanted = tidy(x86_function(&wanted.concat()));
    let (left, _) = named(known, lines);
    assert!(left == wanted, "it is\n{left}\nand not\n{wanted}");
}

/// The text of a function without what nothing reads.
fn tidy(mut function: Function) -> String {
    simplify_once(&mut function).unwrap();
    printed(&function)
}

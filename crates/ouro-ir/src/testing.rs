//! What the tests of more than one module share.

use std::fmt::Write;

use rustc_hash::FxHashMap;

use crate::conventions::StackArguments;
use crate::function::Function;
use crate::text;
use crate::{Called, Calls, Conventions, Count, Gives, Place, Reached, Runs, Stop};

pub(crate) mod made_up;
pub(crate) mod runs;

/// The spaces of the language these tests make their functions in.
pub(crate) const TEMPORARY: u32 = 1;
pub(crate) const REGISTER: u32 = 2;
pub(crate) const MEMORY: u32 = 3;
/// The function that reports an overwritten stack guard.
pub(crate) const GUARD: &str = "__stack_chk_fail";
/// A function that writes where its first argument says as many bytes as
/// its second says.
pub(crate) const WRITER: &str = "snprintf";

/// The names of the spaces, by their numbers.
pub(crate) fn spaces() -> [crate::Name; 4] {
    ["const", "unique", "register", "ram"].map(Into::into)
}

pub(crate) const fn register(offset: u64, size: u32) -> Place {
    Place {
        space: REGISTER,
        offset,
        size,
    }
}

/// Two registers for arguments, the first of them for the result, one a
/// callee keeps, and the stack pointer. The least significant byte comes
/// first, in a register and in memory.
pub(crate) fn conventions() -> Conventions {
    Conventions {
        bigendian: false,
        register: Some(REGISTER),
        unique: Some(TEMPORARY),
        ranks: vec![0, 3, 2, 1],
        arguments: vec![register(0, 8), register(8, 8)],
        results: vec![register(0, 8)],
        unaffected: vec![register(16, 8)],
        pointer: register(32, 8),
        extra_pop: 0,
        integers: vec![register(0, 8), register(8, 8)],
        integer_result: Some(register(0, 8)),
        reals: vec![register(64, 16)],
        by_place: false,
        stack: None,
        guards: vec![GUARD.into()],
        writes: vec![(WRITER.into(), 0, 1)],
        memory_bigendian: false,
        entered: vec![],
    }
}

/// What a test's program says of a callee it does not know.
pub(crate) const NOBODY: Called = Called {
    name: None,
    count: Count::AsSet,
    reals: Vec::new(),
    real_result: None,
    gives: Gives::Unknown,
    idle: 0..0,
};

/// One thing [`Callees`] was asked.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Question {
    At(u64),
    Through(u64),
    Nobody,
    Overwrites(u64),
    Conversions(u64),
    Takes(u64),
    Depth,
    GivesPair,
}

/// A program as a test says it is: the functions at addresses, what is
/// imported at slots, which registers functions leave changed, and how
/// many values the format texts at addresses ask for, and how wide each
/// is. Of anything else it knows nothing. It keeps what it was asked, in
/// order.
#[derive(Default)]
pub(crate) struct Callees {
    pub at: FxHashMap<u64, Called>,
    pub through: FxHashMap<u64, Called>,
    pub overwrites: FxHashMap<u64, Runs>,
    pub formats: FxHashMap<u64, u32>,
    pub takes: FxHashMap<u64, Vec<u32>>,
    pub depth: i64,
    pub gives_pair: bool,
    pub handed: Option<(usize, usize)>,
    /// The registers that it hands on by each call, and those that were written for
    /// each.
    pub handed_on: u8,
    pub written_for: Option<u8>,
    pub named: Option<usize>,
    pub jumps_out: Vec<u64>,
    /// What a function uses of what each argument leads to.
    pub reaches: FxHashMap<u64, Vec<Reached>>,
    /// The function that reports an overwritten stack guard.
    pub report: Option<u64>,
    pub asked: Vec<Question>,
}

impl Calls for Callees {
    fn at(&mut self, target: u64) -> Result<Called, Stop> {
        self.asked.push(Question::At(target));
        Ok(self.at.get(&target).cloned().unwrap_or(NOBODY))
    }

    fn through(&mut self, slot: u64) -> Result<Called, Stop> {
        self.asked.push(Question::Through(slot));
        Ok(self.through.get(&slot).cloned().unwrap_or(NOBODY))
    }

    fn nobody(&mut self) -> Result<Called, Stop> {
        self.asked.push(Question::Nobody);
        Ok(NOBODY)
    }

    fn reports_the_guard(&self, target: u64) -> bool {
        self.report == Some(target)
    }

    fn reaches(&self, target: u64, index: u32) -> Option<Reached> {
        self.reaches.get(&target)?.get(index as usize).copied()
    }

    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop> {
        self.asked.push(Question::Overwrites(target));
        Ok(self.overwrites.get(&target).cloned())
    }

    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop> {
        self.asked.push(Question::Conversions(address));
        Ok(self.formats.get(&address).copied())
    }

    fn takes(
        &mut self,
        _: &crate::Name,
        address: u64,
        _: u32,
        _: bool,
    ) -> Result<Option<Vec<u32>>, Stop> {
        self.asked.push(Question::Takes(address));
        Ok(self.takes.get(&address).cloned())
    }

    fn depth(&mut self) -> Result<i64, Stop> {
        self.asked.push(Question::Depth);
        Ok(self.depth)
    }

    fn gives_pair(&mut self) -> Result<bool, Stop> {
        self.asked.push(Question::GivesPair);
        Ok(self.gives_pair)
    }

    fn handed(&mut self) -> Result<Option<(usize, usize)>, Stop> {
        Ok(self.handed)
    }

    fn handed_on(&self, _address: u64) -> u8 {
        self.handed_on
    }

    fn written_for(&self, _address: u64) -> Option<u8> {
        self.written_for
    }

    fn named(&self) -> Option<usize> {
        self.named
    }

    fn jumps_out(&mut self, address: u64) -> Result<bool, Stop> {
        Ok(self.jumps_out.contains(&address))
    }
}

/// The registers of x86-64 the functions of [`x86_function`] are given.
pub(crate) const RAX: Place = register(0, 8);
pub(crate) const RDX: Place = register(0x10, 8);
pub(crate) const RSP: Place = register(0x20, 8);
pub(crate) const RSI: Place = register(0x30, 8);
pub(crate) const RDI: Place = register(0x38, 8);
pub(crate) const XMM0: Place = register(0x1200, 8);
pub(crate) const XMM1: Place = register(0x1220, 8);

/// How two whole numbers and two floating-point ones are passed on Linux.
pub(crate) fn x86() -> Conventions {
    let integers = vec![RDI, RSI];
    let reals = vec![XMM0, XMM1];
    Conventions {
        arguments: [&integers[..], &reals].concat(),
        results: vec![RAX, XMM0, RDX],
        pointer: RSP,
        integers,
        integer_result: Some(RAX),
        reals,
        ..conventions()
    }
}

/// The same with what the registers do not hold on the stack, a word past the
/// pointer.
pub(crate) fn on_the_stack() -> Conventions {
    let stack = StackArguments {
        first: 8,
        word: 8,
        windows: false,
    };
    Conventions {
        stack: Some(stack),
        ..x86()
    }
}

/// A function from its text after the registers it is given and some
/// constants: what the tests of numbers and of calls are written in.
pub(crate) fn x86_function(body: &str) -> Function {
    let mut text = String::from("func.func @f() {\n");
    let wide = |register| Place {
        size: 16,
        ..register
    };
    for (name, place) in [
        ("rax", RAX),
        ("rdi", RDI),
        ("rsi", RSI),
        ("rsp", RSP),
        ("rdx", RDX),
        ("xmm0", wide(XMM0)),
        ("xmm1", wide(XMM1)),
    ] {
        let (offset, size) = (place.offset, place.size);
        let bits = 8 * size;
        let place = format!("#pcode.varnode<\"register\", {offset}, {size}>");
        writeln!(
            text,
            "%{name} = \"pcode.input\"() <{{varnode = {place}}}> : () -> i{bits}"
        )
        .unwrap();
    }
    for (name, value, bits) in [
        ("zero", 0, 32),
        ("half", 0x3FE0_0000_0000_0000_u64, 64),
        ("eight", 8, 64),
        ("address", 0x10_1180, 64),
    ] {
        let held = format!("{value} : i{bits}");
        writeln!(
            text,
            "%{name} = \"pcode.const\"() <{{value = {held}}}> : () -> i{bits}"
        )
        .unwrap();
    }
    text::read(&(text + body + "}"), &spaces()).unwrap()
}

/// The text of a function, to hold one against another.
pub(crate) fn printed(function: &Function) -> String {
    text::write(function, "f", &spaces())
}

/// Values with their types, as an operation reads them. One that names no
/// type has 64 bits: `r`, or `w: i128`.
fn typed(values: &[&str]) -> (String, String) {
    let typed = |value| str::split_once(value, ": ").unwrap_or((value, "i64"));
    let (names, types): (Vec<_>, Vec<_>) = values.iter().map(|value| typed(value)).unzip();
    let names: Vec<_> = names.iter().map(|name| format!("%{name}")).collect();
    (names.join(", "), types.join(", "))
}

/// A return of values.
pub(crate) fn back(values: &[&str]) -> String {
    let (names, types) = typed(values);
    format!("\"pcode.return\"({names}) : ({types}) -> ()\n")
}

/// A call of what is at 0x1000 before its arguments are found: it reads each
/// value in its register. `given` are its results, of 64 bits each.
pub(crate) fn untrimmed(given: &str, held: &[(&str, Place)]) -> String {
    let place = |place: &Place| {
        let Place { offset, size, .. } = place;
        format!("#pcode.varnode<\"register\", {offset}, {size}>")
    };
    let places: Vec<_> = held.iter().map(|(_, register)| place(register)).collect();
    let values: Vec<_> = held.iter().map(|(value, _)| *value).collect();
    let (names, types) = typed(&values);
    format!(
        "{given} = \"pcode.call\"({names}) <{{target = 4096 : ui64, inputs = [{}]}}> : \
         ({types}) -> ({})\n",
        places.join(", "),
        vec!["i64"; given.split(',').count()].join(", ")
    )
}

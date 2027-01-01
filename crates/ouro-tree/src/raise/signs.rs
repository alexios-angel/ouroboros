//! Which variables hold signed numbers, and which floating-point ones.
//!
//! A variable read as a signed number and never as an unsigned one is signed:
//! that is seen from how it is compared, divided and widened, and from the
//! cases of a `switch` on it. One that a floating-point number is worked out
//! of or put into holds such numbers, and so does every variable one of them
//! is copied to or from.

use ouro_core::Opcode;
use ouro_ir::kinds::{Cf, High, Kind, Pcode, Upstream};
use ouro_ir::{Function, OpId, Place, Signature, ValueId};
use rustc_hash::FxHashMap;

use super::calls;
use super::inline::{self, InPlace};

/// Whether an operation gives a floating-point number.
const fn makes_real(opcode: Opcode) -> bool {
    use Opcode::{
        Ceil, FloatAbs, FloatAdd, FloatDiv, FloatMult, FloatNeg, FloatSqrt, FloatSub, FloatToFloat,
        Floor, IntToFloat, Round,
    };
    matches!(
        opcode,
        FloatAdd
            | FloatSub
            | FloatMult
            | FloatDiv
            | FloatNeg
            | FloatAbs
            | FloatSqrt
            | IntToFloat
            | FloatToFloat
            | Ceil
            | Floor
            | Round
    )
}

/// Whether an operation reads floating-point numbers.
pub(super) const fn reads_reals(opcode: Opcode) -> bool {
    use Opcode::{FloatEqual, FloatLess, FloatLessEqual, FloatNan, FloatNotEqual, Trunc};
    makes_real(opcode) && !matches!(opcode, Opcode::IntToFloat)
        || matches!(
            opcode,
            FloatEqual | FloatNotEqual | FloatLess | FloatLessEqual | FloatNan | Trunc
        )
}

/// What the values are that a computation reads: one of the marks below, or
/// none of them.
const fn reads_as(opcode: Opcode) -> u8 {
    use Opcode::{
        IntDiv, IntLess, IntLessEqual, IntRem, IntRight, IntSDiv, IntSExt, IntSLess, IntSLessEqual,
        IntSRem, IntSRight, IntToFloat,
    };
    match opcode {
        IntSLess | IntSLessEqual | IntSDiv | IntSRem | IntSRight | IntSExt | IntToFloat => SIGNED,
        IntLess | IntLessEqual | IntDiv | IntRem | IntRight => UNSIGNED,
        _ if reads_reals(opcode) => REAL,
        _ => 0,
    }
}

/// What a `switch` goes by, before a cast made an index of it.
fn flag_of(function: &Function, switch: OpId) -> ValueId {
    let flag = function[switch].operands()[0];
    match function.maker(flag).map(|maker| &function[maker]) {
        Some(cast) if *cast.kind() == Upstream::IndexCast => cast.operands()[0],
        _ => flag,
    }
}

/// What a `switch` goes by, whether it is a signed number, and the number of
/// each way on but the first, read the same way. What was meant is the
/// reading that has the numbers closer together, or nearer to zero; `None`
/// says that both are the same.
pub(super) fn numbered(function: &Function, op: OpId) -> (ValueId, Option<bool>, Vec<i128>) {
    let flag = flag_of(function, op);
    let Kind::Cf(Cf::Switch { cases, .. }) = function[op].kind() else {
        return (flag, None, Vec::new());
    };
    let signed: Vec<i128> = cases.iter().map(|case| i128::from(*case)).collect();
    let bits = function.bits_of(flag).unwrap_or(64).min(64);
    let plain: Vec<i128> = signed.iter().map(|case| case & ((1 << bits) - 1)).collect();
    if signed == plain {
        return (flag, None, plain);
    }
    let all_below_zero = signed.iter().all(|case| *case < 0);
    let keeps = all_below_zero || reach(&signed) < reach(&plain);
    (flag, Some(keeps), if keeps { signed } else { plain })
}

/// How far the least and the most of some numbers lie from each other.
fn reach(numbers: &[i128]) -> i128 {
    let (least, most) = (numbers.iter().min(), numbers.iter().max());
    most.zip(least).map_or(0, |(most, least)| most - least)
}

/// Marks of a variable: it is read as a signed number, or as an unsigned one,
/// or it holds floating-point numbers.
const SIGNED: u8 = 1;
const UNSIGNED: u8 = 2;
const REAL: u8 = 4;
const ALL: u8 = SIGNED | UNSIGNED | REAL;

/// Which variables turned out to belong together, by their numbers.
struct Webs<'m> {
    /// Another one that each belongs to, or the variable itself.
    above: Vec<u32>,
    marks: &'m mut [u8],
}

impl Webs<'_> {
    fn find(&mut self, mut key: u32) -> u32 {
        while self.above[key as usize] != key {
            let above = self.above[key as usize];
            self.above[key as usize] = self.above[above as usize];
            key = above;
        }
        key
    }

    /// Have the two of each pair belong together. The one that all of them
    /// belong to has the marks of each, as far as `which` says.
    fn join(&mut self, pairs: &[(u32, u32)], which: u8) {
        for (one, other) in pairs {
            let (one, other) = (self.find(*one), self.find(*other));
            self.above[one as usize] = other;
            self.marks[other as usize] |= self.marks[one as usize] & which;
        }
    }

    /// Give those marks to each one of the pairs.
    fn spread(&mut self, pairs: &[(u32, u32)], which: u8) {
        for key in pairs.iter().flat_map(|(one, other)| [*one, *other]) {
            let first = self.find(key);
            self.marks[key as usize] |= self.marks[first as usize] & which;
        }
    }
}

/// What a variable is told by while its sign is looked for. A value is its
/// own number, and the others have the numbers after those of the values.
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
enum Thing {
    /// What came in at a place: every part of a parameter that starts there.
    Input(u32, u64),
    /// An object of the stack frame that is read or written whole.
    Frame(i64),
    /// A global that is read or written whole, so many bits of it.
    Global(u64, u32),
}

/// What was found of the variables of a function.
pub(super) struct Signs<'a> {
    function: &'a Function,
    /// The number of each thing, where it has one. What came in has the number
    /// of the first value that did.
    things: FxHashMap<Thing, u32>,
    /// The marks of each variable, by these numbers.
    marks: Vec<u8>,
    /// All the marks that were given to any.
    given: u8,
    /// Two that hold the same, as one is handed on to the other.
    handed: Vec<(u32, u32)>,
    /// A place in memory, and what is read from there or written to it.
    whole: Vec<(Thing, u32)>,
}

impl<'a> Signs<'a> {
    pub(super) fn new(function: &'a Function) -> Self {
        Self {
            function,
            things: FxHashMap::default(),
            marks: vec![0; function.value_count()],
            given: 0,
            handed: Vec::new(),
            whole: Vec::new(),
        }
    }

    fn mark(&mut self, values: impl IntoIterator<Item = ValueId>, mark: u8) {
        if mark != 0 {
            for value in values {
                self.marks[value.index()] |= mark;
                self.given |= mark;
            }
        }
    }

    /// Note what an operation says of the values it reads and makes.
    pub(super) fn hear(&mut self, op: OpId) {
        let function = self.function;
        let read = function[op].operands();
        match function[op].kind() {
            Kind::Compute(opcode) => {
                let read = match opcode {
                    // It says nothing of the number it goes by.
                    Opcode::IntSRight | Opcode::IntRight => &read[..1],
                    _ => read,
                };
                self.mark(read.iter().copied(), reads_as(*opcode));
                if makes_real(*opcode) {
                    self.mark(function.results(op), REAL);
                }
            }
            Kind::Pcode(Pcode::Input { varnode }) => self.came_in(*varnode, function.result(op)),
            Kind::Pcode(Pcode::Load | Pcode::Store) => self.kept(op),
            Kind::Pcode(Pcode::Return { returns_real: true }) => {
                self.mark(read.iter().copied(), REAL);
            }
            Kind::Cf(_) => self.handed_on(op),
            kind if inline::is_call(kind) => {
                let (reals, gives_real) = calls::reals_of(kind);
                let given = calls::given(function, op);
                let reals = reals.iter().filter_map(|index| given.get(*index as usize));
                self.mark(reals.copied(), REAL);
                self.mark(function.results(op).filter(|_| gives_real), REAL);
            }
            _ => {}
        }
    }

    /// Note that what came in at a place is this value. Another may have come
    /// in there too, of another width.
    fn came_in(&mut self, place: Place, value: ValueId) {
        let key = value.index() as u32;
        let thing = Thing::Input(place.space, place.offset);
        let first = *self.things.entry(thing).or_insert(key);
        if first != key {
            self.handed.push((first, key));
        }
    }

    /// Note what an operation reads or writes whole.
    fn kept(&mut self, op: OpId) {
        let Some(access) = Access::of(self.function, op) else {
            return;
        };
        match access.whole() {
            Some(Whole::Field(true)) => self.mark([access.value], REAL),
            Some(Whole::Variable(thing)) if self.function.constant(access.value).is_none() => {
                self.whole.push((thing, access.value.index() as u32));
            }
            _ => {}
        }
    }

    /// Note what takes what where control goes on: each argument of a block,
    /// and a value it is handed. A number is what no variable holds, and what
    /// nothing sets is not either: many variables that have nothing to do with
    /// each other are handed it.
    fn handed_on(&mut self, op: OpId) {
        let function = self.function;
        if let Kind::Cf(Cf::Switch { .. }) = function[op].kind()
            && let (flag, Some(signed), _) = numbered(function, op)
        {
            self.mark([flag], if signed { SIGNED } else { UNSIGNED });
        }
        let is_held = |value: ValueId| {
            let maker = function.maker(value);
            function.constant(value).is_none()
                && maker.is_none_or(|op| !inline::gives_nothing(function[op].kind()))
        };
        for (block, handed) in function.ways(op) {
            let pairs = function[block].args().iter().zip(handed);
            let held = pairs.filter(|(_, source)| is_held(**source));
            let held = held.map(|(target, source)| (target.index() as u32, source.index() as u32));
            self.handed.extend(held);
        }
    }

    /// Give every variable what the ones it is copied to and from have, once
    /// all operations were heard.
    pub(super) fn settle(&mut self, signature: &Signature) {
        for (index, _) in &signature.reals {
            let register = signature.registers.get(*index as usize);
            if let Some(key) = register.and_then(|place| self.input(*place)) {
                self.marks[key] |= REAL;
                self.given |= REAL;
            }
        }
        let whole = self.kept_whole();
        let mut webs = Webs {
            above: (0..self.marks.len() as u32).collect(),
            marks: &mut self.marks,
        };
        webs.join(&self.handed, ALL);
        webs.spread(&self.handed, ALL);
        if !whole.is_empty() {
            webs.join(&whole, REAL);
            webs.spread(&self.handed, REAL);
            webs.spread(&whole, REAL);
        }
    }

    /// The places in memory that are read or written whole, each with what is
    /// read or written. They only say where floating-point numbers are, so none
    /// does where there are no such numbers.
    fn kept_whole(&mut self) -> Vec<(u32, u32)> {
        if self.given & REAL == 0 {
            return Vec::new();
        }
        let whole = std::mem::take(&mut self.whole).into_iter();
        whole
            .map(|(thing, key)| (self.number(thing), key))
            .collect()
    }

    /// The number of a thing, a new one where it has none.
    fn number(&mut self, thing: Thing) -> u32 {
        let next = self.marks.len() as u32;
        let found = *self.things.entry(thing).or_insert(next);
        if found == next {
            self.marks.push(0);
        }
        found
    }

    /// The number of what came in at a place.
    fn input(&self, place: Place) -> Option<usize> {
        let key = self.things.get(&Thing::Input(place.space, place.offset));
        key.map(|key| *key as usize)
    }

    /// Whether a value lives in a variable that is signed.
    pub(super) fn is_signed(&self, value: ValueId) -> bool {
        self.marks[value.index()] == SIGNED
    }

    /// Whether what comes in at a place is read as a signed number.
    pub(super) fn is_signed_input(&self, place: Place) -> bool {
        let key = self.input(place);
        key.is_some_and(|key| self.marks[key] == SIGNED)
    }

    /// Whether a value lives in a variable that holds floating-point numbers.
    pub(super) fn is_real_place(&self, value: ValueId) -> bool {
        self.marks[value.index()] & REAL != 0
    }

    /// Whether an object of the frame holds floating-point numbers.
    pub(super) fn is_real_object(&self, offset: i64) -> bool {
        self.is_real_thing(Thing::Frame(offset))
    }

    fn is_real_thing(&self, thing: Thing) -> bool {
        let key = self.things.get(&thing);
        key.is_some_and(|key| self.marks[*key as usize] & REAL != 0)
    }

    /// Whether what is written for a value is a floating-point number: the
    /// variable it lives in, or what works it out where that is written in
    /// place.
    pub(super) fn is_real(&self, chosen: &InPlace, value: ValueId) -> bool {
        match self.function.maker(value) {
            Some(op) if chosen.has(value) => self.gives_real(chosen, op),
            _ => self.is_real_place(value),
        }
    }

    /// Whether what an operation is written as is a floating-point number.
    pub(super) fn gives_real(&self, chosen: &InPlace, op: OpId) -> bool {
        let held = &self.function[op];
        match held.kind() {
            Kind::Compute(Opcode::Copy) => self.is_real(chosen, held.operands()[0]),
            Kind::Compute(opcode) => makes_real(*opcode),
            Kind::Pcode(Pcode::Input { .. }) => self.is_real_place(self.function.result(op)),
            Kind::Pcode(Pcode::Load) => {
                match Access::of(self.function, op).and_then(|load| load.whole()) {
                    Some(Whole::Field(is_real)) => is_real,
                    _ => self.is_real_place(self.function.result(op)),
                }
            }
            kind => calls::reals_of(kind).1,
        }
    }

    /// Whether what a store writes is a floating-point number.
    pub(super) fn stores_real(&self, chosen: &InPlace, store: OpId) -> bool {
        let Some(store) = Access::of(self.function, store) else {
            return false;
        };
        match store.whole() {
            Some(Whole::Field(is_real)) => is_real,
            Some(Whole::Variable(thing)) => self.is_real_thing(thing),
            None => self.is_real(chosen, store.value),
        }
    }
}

/// What is read or written whole.
enum Whole {
    /// A variable of the frame or a global.
    Variable(Thing),
    /// A field, and whether it is declared a floating-point number.
    Field(bool),
}

/// A load or a store: an address, and the value that is read from there or
/// written to it.
struct Access<'a> {
    function: &'a Function,
    address: ValueId,
    value: ValueId,
}

impl<'a> Access<'a> {
    fn of(function: &'a Function, op: OpId) -> Option<Self> {
        let held = &function[op];
        let (address, value) = match held.kind() {
            Kind::Pcode(Pcode::Load) => (held.operands()[0], function.result(op)),
            Kind::Pcode(Pcode::Store) => (held.operands()[0], held.operands()[1]),
            _ => return None,
        };
        Some(Self {
            function,
            address,
            value,
        })
    }

    /// What is read or written whole, where anything is.
    fn whole(&self) -> Option<Whole> {
        let bits = self.function.bits_of(self.value)?;
        let is_whole = |size: i64| 8 * size == i64::from(bits);
        match self.function[self.function.maker(self.address)?].kind() {
            Kind::High(High::Member { size, real, .. }) if is_whole(*size) => {
                Some(Whole::Field(*real))
            }
            Kind::High(High::Var { offset, size }) if is_whole(*size) => {
                Some(Whole::Variable(Thing::Frame(*offset)))
            }
            Kind::High(High::Symbol {
                address,
                text: None,
                ..
            }) => Some(Whole::Variable(Thing::Global(*address, bits))),
            _ => None,
        }
    }
}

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
use smallvec::SmallVec;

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

/// The values an operation reads as signed numbers (`Some(true)`) or as
/// unsigned ones (`Some(false)`).
fn read_as(function: &Function, op: OpId) -> (SmallVec<[ValueId; 2]>, Option<bool>) {
    use Opcode::{
        IntDiv, IntLess, IntLessEqual, IntRem, IntRight, IntSDiv, IntSExt, IntSLess, IntSLessEqual,
        IntSRem, IntSRight, IntToFloat,
    };
    let held = &function[op];
    let signed = match held.kind() {
        Kind::Cf(Cf::Switch { .. }) => {
            let (flag, signed, _) = numbered(function, op);
            return (SmallVec::from_slice(&[flag]), signed);
        }
        Kind::Compute(
            IntSLess | IntSLessEqual | IntSDiv | IntSRem | IntSRight | IntSExt | IntToFloat,
        ) => true,
        Kind::Compute(IntLess | IntLessEqual | IntDiv | IntRem | IntRight) => false,
        _ => return (SmallVec::new(), None),
    };
    let shifts = matches!(held.kind(), Kind::Compute(IntSRight | IntRight));
    let read = if shifts {
        &held.operands()[..1]
    } else {
        held.operands()
    };
    (SmallVec::from_slice(read), Some(signed))
}

/// What a `switch` goes by, whether it is a signed number, and the number of
/// each way on but the first, read the same way. What was meant is the
/// reading that has the numbers closer together, or nearer to zero; `None`
/// says that both are the same.
pub(super) fn numbered(function: &Function, op: OpId) -> (ValueId, Option<bool>, Vec<i128>) {
    let mut flag = function[op].operands()[0];
    if let Some(maker) = function.maker(flag)
        && *function[maker].kind() == Upstream::IndexCast
    {
        flag = function[maker].operands()[0];
    }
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

/// Which things turned out to belong together, by their numbers.
struct Joined(Vec<u32>);

impl Joined {
    fn find(&mut self, mut key: u32) -> u32 {
        while self.0[key as usize] != key {
            let above = self.0[key as usize];
            self.0[key as usize] = self.0[above as usize];
            key = above;
        }
        key
    }

    fn join(&mut self, one: u32, other: u32) {
        let (one, other) = (self.find(one), self.find(other));
        self.0[one as usize] = other;
    }

    /// Every key that belongs together with one of `keys`.
    fn spread(&mut self, keys: &[u32]) -> Vec<bool> {
        let count = self.0.len();
        let mut roots = vec![false; count];
        for key in keys {
            roots[self.find(*key) as usize] = true;
        }
        (0..count as u32)
            .map(|key| roots[self.find(key) as usize])
            .collect()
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

/// What the operations of a function say of its variables, by the numbers of
/// these.
#[derive(Default)]
struct Said {
    signed: Vec<u32>,
    unsigned: Vec<u32>,
    reals: Vec<u32>,
    /// Two that hold the same, as one is handed on to the other.
    handed: Vec<(u32, u32)>,
    /// A place in memory, and what is read from there or written to it.
    whole: Vec<(u32, u32)>,
}

/// What was found.
pub(super) struct Signs {
    things: FxHashMap<Thing, u32>,
    /// How many numbers were given out.
    count: u32,
    signed: Vec<bool>,
    real: Vec<bool>,
}

impl Signs {
    pub(super) fn of(function: &Function, ops: &[OpId], signature: &Signature) -> Self {
        let mut found = Self {
            things: FxHashMap::default(),
            count: function.value_count() as u32,
            signed: Vec::new(),
            real: Vec::new(),
        };
        let mut said = Said::default();
        for op in ops {
            found.hear(function, *op, signature, &mut said);
        }
        for (target, source) in handed_on(function, ops) {
            let pair = (found.key(function, target), found.key(function, source));
            said.handed.push(pair);
        }
        found.settle(&said);
        found
    }

    /// Note what an operation says of the values it reads and makes.
    fn hear(&mut self, function: &Function, op: OpId, signature: &Signature, said: &mut Said) {
        let (read, keeps) = read_as(function, op);
        if let Some(keeps) = keeps {
            let into = if keeps {
                &mut said.signed
            } else {
                &mut said.unsigned
            };
            into.extend(read.iter().map(|value| self.key(function, *value)));
        }
        let reals = reals_of(function, op, signature).into_iter();
        said.reals
            .extend(reals.map(|value| self.key(function, value)));
        said.whole.extend(self.kept_whole(function, op));
    }

    /// Give every variable what the ones it is copied to and from have.
    fn settle(&mut self, said: &Said) {
        let mut webs = Joined((0..self.count).collect());
        for (one, other) in &said.handed {
            webs.join(*one, *other);
        }
        let (signed, unsigned) = (webs.spread(&said.signed), webs.spread(&said.unsigned));
        for (one, other) in &said.whole {
            webs.join(*one, *other);
        }
        self.real = webs.spread(&said.reals);
        let kept = signed.iter().zip(&unsigned).zip(&self.real);
        self.signed = kept
            .map(|((signed, unsigned), real)| *signed && !unsigned && !real)
            .collect();
    }

    fn thing(&mut self, thing: Thing) -> u32 {
        let next = self.count;
        let found = *self.things.entry(thing).or_insert(next);
        self.count += u32::from(found == next);
        found
    }

    /// The number of the variable a value lives in.
    fn key(&mut self, function: &Function, value: ValueId) -> u32 {
        match input_of(function, value) {
            Some(place) => self.thing(Thing::Input(place.space, place.offset)),
            None => value.index() as u32,
        }
    }

    fn known_key(&self, function: &Function, value: ValueId) -> usize {
        input_of(function, value)
            .and_then(|place| self.things.get(&Thing::Input(place.space, place.offset)))
            .map_or(value.index(), |key| *key as usize)
    }

    /// What an operation reads or writes whole, with the value that it reads
    /// from there or writes to it.
    fn kept_whole(&mut self, function: &Function, op: OpId) -> Option<(u32, u32)> {
        let (address, value) = memory_of(function, op)?;
        if function.constant(value).is_some() {
            return None;
        }
        let thing = place_of(function, address, value)?;
        Some((self.thing(thing), self.key(function, value)))
    }

    /// Whether a value lives in a variable that is signed.
    pub(super) fn is_signed(&self, function: &Function, value: ValueId) -> bool {
        self.signed[self.known_key(function, value)]
    }

    /// Whether what comes in at a place is read as a signed number.
    pub(super) fn is_signed_input(&self, place: Place) -> bool {
        let key = self.things.get(&Thing::Input(place.space, place.offset));
        key.is_some_and(|key| self.signed[*key as usize])
    }

    /// Whether a value lives in a variable that holds floating-point numbers.
    pub(super) fn is_real_place(&self, function: &Function, value: ValueId) -> bool {
        self.real[self.known_key(function, value)]
    }

    /// Whether an object of the frame holds floating-point numbers.
    pub(super) fn is_real_object(&self, offset: i64) -> bool {
        let key = self.things.get(&Thing::Frame(offset));
        key.is_some_and(|key| self.real[*key as usize])
    }

    /// Whether what is written for a value is a floating-point number: the
    /// variable it lives in, or what works it out where that is written in
    /// place.
    pub(super) fn is_real(&self, function: &Function, chosen: &InPlace, value: ValueId) -> bool {
        match function.maker(value) {
            Some(op) if chosen.has(value) => self.gives_real(function, chosen, op),
            _ => self.is_real_place(function, value),
        }
    }

    /// Whether what an operation is written as is a floating-point number.
    pub(super) fn gives_real(&self, function: &Function, chosen: &InPlace, op: OpId) -> bool {
        let held = &function[op];
        match held.kind() {
            Kind::Compute(Opcode::Copy) => self.is_real(function, chosen, held.operands()[0]),
            Kind::Compute(opcode) => makes_real(*opcode),
            Kind::Pcode(Pcode::Input { .. }) => self.is_real_place(function, function.result(op)),
            Kind::Pcode(Pcode::Load) => {
                let value = function.result(op);
                real_field(function, held.operands()[0], value)
                    .unwrap_or_else(|| self.is_real_place(function, value))
            }
            kind => calls::reals_of(kind).1,
        }
    }

    /// Whether what a store writes is a floating-point number.
    pub(super) fn stores_real(&self, function: &Function, chosen: &InPlace, store: OpId) -> bool {
        let Some((address, value)) = memory_of(function, store) else {
            return false;
        };
        if let Some(real) = real_field(function, address, value) {
            return real;
        }
        match place_of(function, address, value) {
            Some(thing) => {
                let key = self.things.get(&thing);
                key.is_some_and(|key| self.real[*key as usize])
            }
            None => self.is_real(function, chosen, value),
        }
    }
}

/// Where a value came in, when it is one the function was given.
fn input_of(function: &Function, value: ValueId) -> Option<Place> {
    match function[function.maker(value)?].kind() {
        Kind::Pcode(Pcode::Input { varnode }) => Some(*varnode),
        _ => None,
    }
}

/// The address and the value of a load or a store.
fn memory_of(function: &Function, op: OpId) -> Option<(ValueId, ValueId)> {
    let held = &function[op];
    match held.kind() {
        Kind::Pcode(Pcode::Load) => Some((held.operands()[0], function.result(op))),
        Kind::Pcode(Pcode::Store) => Some((held.operands()[0], held.operands()[1])),
        _ => None,
    }
}

/// The variable of the frame or the global that is read or written whole at
/// an address, as wide as `value` is.
fn place_of(function: &Function, address: ValueId, value: ValueId) -> Option<Thing> {
    let bits = function.bits_of(value)?;
    match function[function.maker(address)?].kind() {
        Kind::High(High::Var { offset, size }) if 8 * *size == i64::from(bits) => {
            Some(Thing::Frame(*offset))
        }
        Kind::High(High::Symbol {
            address,
            text: None,
            ..
        }) => Some(Thing::Global(*address, bits)),
        _ => None,
    }
}

/// Whether the field at an address, read or written whole, is declared a
/// floating-point number. None for what is no such field.
fn real_field(function: &Function, address: ValueId, value: ValueId) -> Option<bool> {
    match function[function.maker(address)?].kind() {
        Kind::High(High::Member { size, real, .. })
            if function.bits_of(value).map(i64::from) == Some(8 * *size) =>
        {
            Some(*real)
        }
        _ => None,
    }
}

/// The values an operation shows to be floating-point numbers. A constant is
/// whatever reads it, so it is never among them.
fn reals_of(function: &Function, op: OpId, signature: &Signature) -> SmallVec<[ValueId; 4]> {
    let held = &function[op];
    let mut found: SmallVec<[ValueId; 4]> = SmallVec::new();
    match held.kind() {
        Kind::Compute(opcode) => {
            if reads_reals(*opcode) {
                found.extend_from_slice(held.operands());
            }
            if makes_real(*opcode) {
                found.push(function.result(op));
            }
        }
        Kind::Pcode(Pcode::Input { varnode }) if is_real_parameter(signature, *varnode) => {
            found.push(function.result(op));
        }
        Kind::Pcode(Pcode::Return { returns_real: true }) => {
            found.extend_from_slice(held.operands());
        }
        Kind::Pcode(Pcode::Load | Pcode::Store) => {
            let real = memory_of(function, op)
                .filter(|(address, value)| real_field(function, *address, *value) == Some(true));
            found.extend(real.map(|(_, value)| value));
        }
        kind => {
            let (reals, gives_real) = calls::reals_of(kind);
            let given = calls::given(function, op);
            let reals = reals.iter();
            found.extend(reals.filter_map(|index| given.get(*index as usize).copied()));
            found.extend(function.results(op).filter(|_| gives_real));
        }
    }
    found.retain(|value| function.constant(*value).is_none());
    found
}

/// Whether what comes in at a place is a parameter that is a floating-point
/// number.
fn is_real_parameter(signature: &Signature, place: Place) -> bool {
    let mut reals = signature.reals.iter();
    reals.any(|(index, _)| {
        let register = signature.registers.get(*index as usize);
        register.is_some_and(|known| (known.space, known.offset) == (place.space, place.offset))
    })
}

/// What takes what from where control goes on: each argument of a block, and
/// a value it is handed. A number is what no variable holds, and what nothing
/// sets is not either: many variables that have nothing to do with each other
/// are handed it.
fn handed_on(function: &Function, ops: &[OpId]) -> Vec<(ValueId, ValueId)> {
    let is_held = |value: ValueId| {
        let maker = function.maker(value);
        function.constant(value).is_none()
            && maker.is_none_or(|op| !inline::gives_nothing(function[op].kind()))
    };
    let mut found = Vec::new();
    for op in ops {
        if !super::goes_on(function[*op].kind()) {
            continue;
        }
        for (block, handed) in function.ways(*op) {
            let pairs = function[block].args().iter().zip(handed);
            let held = pairs.filter(|(_, source)| is_held(**source));
            found.extend(held.map(|(target, source)| (*target, *source)));
        }
    }
    found
}

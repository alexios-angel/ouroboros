//! What a register holds at the end of a way, worked out from the operations
//! on the way that this depends on.

use std::hash::{DefaultHasher, Hash, Hasher};
use std::ops::Range;

use ouro_core::number::{Number, ONE, ZERO, mask};
use ouro_core::{Opcode, evaluate};
use ouro_sleigh::pcode::{CONST_SPACE, Op, Ops, Varnode};
use smallvec::{SmallVec, smallvec};

use crate::ground::Ground;
use crate::way::{address_of, ops_away};

/// Made-up numbers for registers of which nobody knows what they hold: the
/// first, and how far it is from one to the next.
///
/// They tell places on the stack and in objects apart. Nothing else is
/// believed that comes from them.
const MADE_UP: (u64, u64) = (0x7FF0_0000_0000, 0x10_0000);

/// The few numbers that something may be.
pub(crate) type Few = SmallVec<[Number; 2]>;

/// A number, and what it comes from.
#[derive(Clone, Copy, Hash, Debug)]
struct Value {
    number: Number,
    /// Whether a made-up number is in it, so that nobody knows it.
    is_made_up: bool,
    /// Whether the number is in it that a place was given.
    is_given: bool,
}

impl Value {
    const fn known(number: Number) -> Self {
        Self {
            number,
            is_made_up: false,
            is_given: false,
        }
    }

    /// Say that another number is in it.
    const fn mix(&mut self, other: &Self) {
        self.is_made_up |= other.is_made_up;
        self.is_given |= other.is_given;
    }
}

/// Registers, temporaries and places in memory with what each holds, the
/// newest last. One without a value holds something nobody knows.
type Held = Vec<(Varnode, Option<Value>)>;

/// An instruction that a slice is made from.
pub(crate) struct Piece<'a> {
    pub ops: Ops<'a>,
    /// The address after it.
    pub end: u64,
    /// Whether the way goes on from there by its jump.
    pub jumps: bool,
}

impl Piece<'_> {
    /// What the jump on a condition means that is the operation `index`.
    fn turn(&self, (index, op): (usize, Op<'_>)) -> Option<Turn> {
        if op.opcode != Opcode::CBranch {
            return None;
        }
        let to = ops_away(op).and_then(|away| index.checked_add_signed(away as isize));
        let is_over_rest = address_of(op) == Some(self.end);
        let to = to.or_else(|| is_over_rest.then_some(self.ops.count()));
        Some(to.map_or(Turn::Leads(self.jumps), Turn::Skips))
    }
}

/// What a jump on a condition does.
#[derive(Clone, Copy, Hash)]
enum Turn {
    /// Control goes on along the way if the condition is this, and leaves it
    /// if not.
    Leads(bool),
    /// If the condition holds, control goes to the operation of this index in
    /// the same instruction.
    Skips(usize),
}

/// The places that something is made from, as far as what makes them is still
/// to be found.
struct Wanted(Vec<Varnode>);

impl Wanted {
    fn has(&self, made: &Varnode) -> bool {
        self.0.iter().any(|held| held.overlaps(made))
    }

    /// Going back over an operation, want what it reads in place of what it
    /// surely makes.
    fn trade(&mut self, op: Op<'_>, made: Option<Varnode>) {
        if let Some(made) = made {
            self.0.retain(|held| !made.covers(held));
        }
        // What comes first in a jump is where it goes.
        let is_jump = op.opcode == Opcode::CBranch;
        let read = op.inputs.iter().skip(usize::from(is_jump));
        for held in read.filter(|held| held.space != CONST_SPACE) {
            if !self.0.contains(held) {
                self.0.push(*held);
            }
        }
    }
}

/// One step of a slice.
#[derive(Hash)]
struct Step<'a> {
    op: Op<'a>,
    /// How many instructions it is from the end of the way.
    away: usize,
    /// Its place among the operations of its instruction.
    index: usize,
    /// None for an operation that is no jump on a condition.
    turn: Option<Turn>,
    /// Whether the register is made from it. If not, only a test needs it.
    leads: bool,
}

/// A place that can be given a number.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Given {
    /// What the step of this index makes.
    Made(usize),
    /// A place as it is where the way starts.
    Before(Varnode),
    /// What the step of this index asks, a jump within its instruction.
    Asked(usize),
}

impl Given {
    /// The step that comes next where the place has got what it holds.
    const fn next(self) -> usize {
        match self {
            Self::Made(index) => index + 1,
            Self::Before(_) => 0,
            Self::Asked(index) => index,
        }
    }
}

/// How a run along the way went.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Ran {
    /// What the register holds at the end, if that is known.
    pub held: Option<Number>,
    /// Whether a jump on a condition goes another way than this.
    pub is_turned_away: bool,
    /// Where the first table is read that the number given leads to, if the
    /// register is made from what is there.
    pub entry: Option<u64>,
}

impl Ran {
    /// What the register holds at the end, if control gets there.
    fn number(self) -> Option<Number> {
        self.held.filter(|_| !self.is_turned_away)
    }
}

/// The operations on a way that a register depends on.
pub(crate) struct Slice<'a> {
    ground: &'a Ground<'a>,
    /// The register.
    asked: Varnode,
    steps: Vec<Step<'a>>,
    /// What the register is made from, as it is where the way starts.
    leading: Wanted,
    /// That, and what the tests need.
    taken: Wanted,
    /// What is known of these.
    known: Held,
    /// Those of them that hold one of a few numbers.
    few: Vec<(Varnode, Few)>,
    /// How many instructions it is made from.
    count: usize,
    /// How many operations the last instruction has.
    last: usize,
}

impl<'a> Slice<'a> {
    /// What `asked` depends on along these instructions, the last one first.
    pub fn new(
        ground: &'a Ground<'a>,
        pieces: impl Iterator<Item = Piece<'a>>,
        asked: Varnode,
    ) -> Self {
        let mut slice = Self {
            ground,
            asked,
            steps: Vec::new(),
            leading: Wanted(vec![asked]),
            taken: Wanted(vec![asked]),
            known: Vec::new(),
            few: Vec::new(),
            count: 0,
            last: 0,
        };
        for piece in pieces {
            slice.put(&piece);
        }
        slice.steps.reverse();
        slice.make_up();
        slice
    }

    /// Put what is needed of an instruction before what there is.
    fn put(&mut self, piece: &Piece<'a>) {
        if self.count == 0 {
            self.last = piece.ops.count();
        }
        // Where some of it can be skipped, what it writes may stay as it was.
        let mut turns = piece.ops.iter().enumerate().map(|at| piece.turn(at));
        let is_whole = !turns.any(|turn| matches!(turn, Some(Turn::Skips(_))));
        for (index, op) in piece.ops.iter().enumerate().rev() {
            let leads = self.makes(op, true);
            if !leads && op.opcode != Opcode::CBranch && !self.makes(op, false) {
                continue;
            }
            let made = self.ground.target.made_by(op).filter(|_| is_whole);
            self.taken.trade(op, made);
            if leads {
                self.leading.trade(op, made);
            }
            self.steps.push(Step {
                op,
                away: self.count,
                index,
                turn: piece.turn((index, op)),
                leads,
            });
        }
        self.count += 1;
    }

    /// Whether an operation makes something that is wanted, for the register or
    /// for anything at all. A store does if memory is read later.
    fn makes(&self, op: Op<'_>, leads: bool) -> bool {
        let target = self.ground.target;
        if op.opcode == Opcode::Store {
            let mut later = self.steps.iter().filter(|step| step.leads || !leads);
            return later.any(|step| step.op.opcode == Opcode::Load);
        }
        let wanted = if leads { &self.leading } else { &self.taken };
        let made = target.made_by(op);
        made.is_some_and(|made| made.space != target.machine.ram && wanted.has(&made))
    }

    /// Make up numbers for the registers it takes.
    fn make_up(&mut self) {
        let ram = self.ground.target.machine.ram;
        let registers = self.taken.0.iter().filter(|held| held.space != ram);
        for (count, register) in registers.enumerate() {
            let number = Number::from(MADE_UP.0 + count as u64 * MADE_UP.1);
            let value = Value {
                is_made_up: true,
                ..Value::known(number)
            };
            self.known.push((*register, Some(value)));
        }
    }

    /// Say which of the registers that the asked one is made from hold a number
    /// that is known, or one of a few.
    pub fn settle(&mut self, numbers: impl Fn(&Varnode) -> Option<Few>) {
        let leading = &self.leading.0;
        for (register, value) in &mut self.known {
            let few = leading.contains(register).then(|| numbers(register));
            match few.flatten().as_deref() {
                Some([only]) => *value = Some(Value::known(*only)),
                Some(few) => self.few.push((*register, few.into())),
                None => {}
            }
        }
    }

    /// The places that the register is made from, those nearest the end first.
    pub fn places(&self) -> Vec<Given> {
        let makes = |step: &Step<'_>| step.leads && self.ground.target.made_by(step.op).is_some();
        let made = (0..self.steps.len()).rev();
        let made = made.filter(|index| makes(&self.steps[*index]));
        let before = self.leading.0.iter().copied();
        let mut run = Run::new(self);
        run.go(0..self.steps.len());
        // What code keeps on the stack is there under no name.
        let before = before.chain(run.missing).map(Given::Before);
        made.map(Given::Made).chain(before).collect()
    }

    /// The constants below `most` in it, the least first.
    pub fn constants(&self, most: u64) -> Vec<u64> {
        let read = self.steps.iter().flat_map(|step| step.op.inputs);
        let constants = read.filter(|held| held.space == CONST_SPACE && held.offset < most);
        let mut constants: Vec<u64> = constants.map(|held| held.offset).collect();
        constants.sort_unstable();
        constants.dedup();
        constants
    }

    /// Go along the way.
    pub fn run(&self) -> Ran {
        let mut run = Run::new(self);
        run.go(0..self.steps.len());
        run.end()
    }

    /// A number that two slices share only if all runs along them go the same.
    pub fn sum(&self) -> u64 {
        let mut sum = DefaultHasher::new();
        let known = (&self.known, &self.few);
        (&self.asked, &self.steps, known, self.last).hash(&mut sum);
        sum.finish()
    }

    /// Whether a test comes after where this place gets what it holds.
    pub fn is_tested(&self, place: Given) -> bool {
        let later = &self.steps[place.next()..];
        later.iter().any(|step| step.turn.is_some())
    }

    /// Go along the way as far as to where this place gets what it holds.
    pub fn up_to(&self, place: Given) -> Halted<'_> {
        let next = place.next();
        let (place, stop) = match place {
            Given::Before(place) => (Some(place), 0),
            Given::Made(index) => (self.ground.target.made_by(self.steps[index].op), index),
            Given::Asked(index) => (self.steps[index].op.inputs.get(1).copied(), index),
        };
        let mut run = Run::new(self);
        run.go(0..stop);
        Halted { run, place, next }
    }

    /// The few numbers that the register may hold at the end: the one that it
    /// does, or one for each way that it can go.
    pub fn numbers(&self) -> Option<Few> {
        let only = self.run().number().map(|number| smallvec![number]);
        only.or_else(|| self.few_runs()?.into_iter().map(Ran::number).collect())
    }

    /// How it goes where nobody knows one thing that the register hangs on, but
    /// this is one of a few: a run for each. None where more is not known.
    pub fn few_runs(&self) -> Option<Vec<Ran>> {
        self.open().find_map(|(place, few)| self.each(place, &few))
    }

    /// What is not known but is one of a few numbers: what a register holds
    /// where the way starts, and the answer to what a jump within an
    /// instruction asks.
    fn open(&self) -> impl Iterator<Item = (Given, Few)> {
        let few = self.few.iter().cloned();
        let few = few.map(|(register, numbers)| (Given::Before(register), numbers));
        let asks = |index: &usize| matches!(self.steps[*index].turn, Some(Turn::Skips(_)));
        let asked = (0..self.steps.len()).filter(asks).map(Given::Asked);
        few.chain(asked.map(|asked| (asked, smallvec![ZERO, ONE])))
    }

    /// The run for each of these numbers in a place, if all of them get to the
    /// end and say what the register holds there.
    fn each(&self, place: Given, numbers: &[Number]) -> Option<Vec<Ran>> {
        let halted = self.up_to(place);
        let numbers = numbers.iter().map(|number| u64::try_from(*number).ok());
        let runs = numbers.map(|number| Some(halted.go_on(number?)));
        runs.map(|ran| ran.filter(|ran| ran.number().is_some()))
            .collect()
    }
}

/// A run that has halted where a place can be given a number.
pub(crate) struct Halted<'a> {
    run: Run<'a>,
    place: Option<Varnode>,
    /// The step that comes next.
    next: usize,
}

impl Halted<'_> {
    /// Go on to the end with this number in the place.
    pub fn go_on(&self, number: u64) -> Ran {
        let mut run = self.run.clone();
        if let Some(place) = self.place {
            run.give(place, number);
        }
        run.go(self.next..run.slice.steps.len());
        run.end()
    }
}

/// Operations of an instruction that a jump goes over.
#[derive(Clone, Copy)]
struct Skipped {
    /// The instruction, by how far it is from the end of the way.
    away: usize,
    /// The first operation that is not skipped.
    to: usize,
    /// Whether they are skipped for sure. If not, nobody knows.
    is_sure: bool,
}

/// A run along the way.
#[derive(Clone)]
struct Run<'a> {
    slice: &'a Slice<'a>,
    held: Held,
    skipped: Option<Skipped>,
    /// The places in memory that were read, and nobody knows what they hold.
    missing: Vec<Varnode>,
    is_turned_away: bool,
    entry: Option<u64>,
}

impl<'a> Run<'a> {
    fn new(slice: &'a Slice<'a>) -> Self {
        Self {
            slice,
            held: slice.known.clone(),
            skipped: None,
            missing: Vec::new(),
            is_turned_away: false,
            entry: None,
        }
    }

    /// Take these steps.
    fn go(&mut self, steps: Range<usize>) {
        for step in &self.slice.steps[steps] {
            self.step(step);
        }
    }

    fn end(&mut self) -> Ran {
        let asked = self.read(&self.slice.asked);
        Ran {
            held: known(asked),
            is_turned_away: self.is_turned_away,
            entry: self.entry,
        }
    }

    fn give(&mut self, place: Varnode, number: u64) {
        let bits = 8 * place.size.clamp(1, 8);
        let number = Number::from(number & (u64::MAX >> (64 - bits)));
        let value = Value {
            is_given: true,
            ..Value::known(number)
        };
        self.held.push((place, Some(value)));
    }

    fn step(&mut self, step: &Step<'_>) {
        let is_in = |skipped: &Skipped| skipped.away == step.away && step.index < skipped.to;
        let skipped = self.skipped.filter(is_in);
        if skipped.is_some_and(|skipped| skipped.is_sure) {
            return;
        }
        if let Some(turn) = step.turn {
            self.turn(step, turn);
        } else {
            self.make(step, skipped.is_none());
        }
    }

    /// Put what an operation makes where it writes it. If nobody knows whether
    /// it is run, nobody knows what is there.
    fn make(&mut self, step: &Step<'_>, is_run: bool) {
        let Some(place) = self.written(step.op) else {
            return;
        };
        let entry = self.entry;
        let value = self.computed(step.op, place.size);
        if !step.leads {
            self.entry = entry;
        }
        let value = value.filter(|_| is_run);
        self.held.push((place, value));
        // The upper part of a widened number is nought, whatever the rest is.
        let is_known = value.is_some_and(|value| !value.is_made_up);
        if is_run && !is_known && step.op.opcode == Opcode::IntZExt {
            let above = self.above(&place, step.op.inputs[0].size);
            self.held.push((above, Some(Value::known(ZERO))));
        }
    }

    /// Take a jump on a condition.
    fn turn(&mut self, step: &Step<'_>, turn: Turn) {
        let condition = known(self.read(&step.op.inputs[1]));
        let holds = condition.map(|condition| condition != ZERO);
        match turn {
            Turn::Leads(on) => self.is_turned_away |= holds == Some(!on),
            Turn::Skips(to) if holds != Some(false) => {
                let is_sure = holds.is_some();
                self.skipped = Some(Skipped {
                    away: step.away,
                    to,
                    is_sure,
                });
                // It may skip what the way leads to.
                self.is_turned_away |= is_sure && step.away == 0 && to > self.slice.last;
            }
            Turn::Skips(_) => {}
        }
    }

    /// The place that an operation writes. A store to nobody knows where can
    /// change all of memory.
    fn written(&mut self, op: Op<'_>) -> Option<Varnode> {
        let target = self.slice.ground.target;
        if op.opcode != Opcode::Store {
            return target.made_by(op);
        }
        let address = self.read(&op.inputs[1]);
        let place = address.and_then(|address| self.memory(address.number, op.inputs[2].size));
        if place.is_none() {
            let ram = target.machine.ram;
            self.held.retain(|(place, _)| place.space != ram);
        }
        place
    }

    /// What an operation makes or stores, if that is known.
    fn computed(&mut self, op: Op<'_>, size: u32) -> Option<Value> {
        use Opcode::{CallOther, IntSub, IntXor, Load, Store};
        match (op.opcode, op.inputs) {
            (CallOther, _) => None,
            (Store, [_, _, stored]) => self.read(stored),
            (Load, [_, address]) => self.loaded(address, size),
            (IntXor | IntSub, [one, other]) if one == other => Some(Value::known(ZERO)),
            (opcode, inputs) => {
                let values = inputs.iter().map(|input| self.read(input));
                let values: SmallVec<[Value; 2]> = values.collect::<Option<_>>()?;
                let numbers: SmallVec<[Number; 2]> =
                    values.iter().map(|value| value.number).collect();
                let sizes: SmallVec<[u32; 2]> = inputs.iter().map(|input| input.size).collect();
                let mut made = Value::known(evaluate(opcode, &numbers, &sizes, size)?);
                values.iter().for_each(|value| made.mix(value));
                Some(made)
            }
        }
    }

    /// What memory holds at an address, if that is known.
    fn loaded(&mut self, address: &Varnode, size: u32) -> Option<Value> {
        let address = self.read(address)?;
        let place = self.memory(address.number, size)?;
        if self.newest(&place).is_some() {
            return self.read(&place);
        }
        let mut value = self.read(&place)?;
        // What an address leads to is as good as the address.
        value.mix(&address);
        if address.is_given {
            self.entry.get_or_insert(place.offset);
        }
        Some(value)
    }

    /// What was last put where some of `wanted` is, and in what place.
    fn newest(&self, wanted: &Varnode) -> Option<(Varnode, Option<Value>)> {
        let mut newest = self.held.iter().rev();
        newest.find(|(place, _)| place.overlaps(wanted)).copied()
    }

    /// What a place holds, if that is known.
    fn read(&mut self, wanted: &Varnode) -> Option<Value> {
        if wanted.space == CONST_SPACE {
            return Some(Value::known(Number::from(wanted.offset)));
        }
        let Some((place, value)) = self.newest(wanted) else {
            return self.constant(wanted).map(Value::known);
        };
        if !place.covers(wanted) {
            return self.joined(wanted);
        }
        let value = value?;
        let number = self.part(&place, value.number, wanted)?;
        Some(Value { number, ..value })
    }

    /// What a place in memory holds for good.
    fn constant(&mut self, wanted: &Varnode) -> Option<Number> {
        let ground = self.slice.ground;
        if wanted.space != ground.target.machine.ram {
            return None;
        }
        let constant = ground.constant(wanted.offset, wanted.size);
        if constant.is_none() && !self.missing.contains(wanted) {
            self.missing.push(*wanted);
        }
        constant
    }

    /// What a place holds whose bytes were not written all at once.
    fn joined(&mut self, wanted: &Varnode) -> Option<Value> {
        let mut joined = Value::known(ZERO);
        mask(wanted.size)?;
        for offset in wanted.offset..wanted.offset + u64::from(wanted.size) {
            let byte = Varnode {
                size: 1,
                offset,
                ..*wanted
            };
            let value = self.read(&byte)?;
            joined.number |= value.number << self.below(wanted, &byte);
            joined.mix(&value);
        }
        Some(joined)
    }

    /// The bytes `wanted` of the number that a place holds, which has them all.
    fn part(&self, place: &Varnode, number: Number, wanted: &Varnode) -> Option<Number> {
        Some((number >> self.below(place, wanted)) & mask(wanted.size)?)
    }

    /// How many bits of the number in a place are worth less than those of a
    /// part of it.
    fn below(&self, place: &Varnode, part: &Varnode) -> usize {
        let target = self.slice.ground.target;
        let is_bigendian = if place.space == target.machine.ram {
            target.conventions.memory_bigendian
        } else {
            target.conventions.bigendian
        };
        let before = part.offset - place.offset;
        let after = u64::from(place.size - part.size) - before;
        8 * if is_bigendian { after } else { before } as usize
    }

    /// The part of a place that is worth more than its lowest `size` bytes.
    fn above(&self, place: &Varnode, size: u32) -> Varnode {
        let top = Varnode {
            size: place.size - size,
            ..*place
        };
        let is_first = self.below(place, &top) > 0;
        Varnode {
            offset: place.offset + if is_first { 0 } else { u64::from(size) },
            ..top
        }
    }

    fn memory(&self, address: Number, size: u32) -> Option<Varnode> {
        Some(Varnode {
            space: self.slice.ground.target.machine.ram,
            size,
            offset: u64::try_from(address).ok()?,
        })
    }
}

/// A number that comes from no made-up one.
fn known(value: Option<Value>) -> Option<Number> {
    let value = value.filter(|value| !value.is_made_up)?;
    Some(value.number)
}
